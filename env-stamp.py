#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: env-stamp.py, a CLI that captures a redacted, hash-stamped
fingerprint of the current Python environment (interpreter, OS/libc, installed packages,
environment-variable names, tool versions), ranks differences between two stamps, and bisects
package differences against a test command in a throwaway virtualenv.

PURPOSE & SCOPE
- Single-file CLI, prog "env-stamp", description "Capture and compare reproducible environment
  fingerprints."; three subcommands (required): capture, diff, bisect.
- Stdlib core (argparse, dataclasses, fnmatch, hashlib, importlib.metadata, json, os, pathlib,
  platform, re, shutil, sys, sysconfig, time, typing); subprocess imported lazily where used.
  Third-party: packaging (lazily, for platform_tag). Python 3.11+; Termux env-python shebang.
- Privacy by default: environment values are never serialized in cleartext; only variable names
  plus explicitly allowed values appear, with credential URLs masked.

FUNCTIONAL REQUIREMENTS - SUBCOMMAND capture
- Options: --out/-o (write the stamp to this file; otherwise print to stdout);
  -n/--no-redact (flag; prints the stderr warning "WARNING: --no-redact was requested.
  Environment values are not serialized by this implementation." - values still never leak);
  -a/--allow-values (default "", comma-separated variable names allowed in env_redacted);
  -N/--no-paths (flag, "Strip local/file and editable paths" - skips packages whose version
  contains "/ " or starts with file:, git+, http:, https: or /).
- Builds the stamp (see ARCHITECTURE), writes it with --out (printing "Wrote {path}") or prints
  json.dumps(stamp, indent=2, ensure_ascii=False) + "\n" to stdout. Returns 0.

FUNCTIONAL REQUIREMENTS - STAMP DOCUMENT (SCHEMA = 1)
- Key order (write_stamp preserves insertion order, indent=2, one trailing newline): schema,
  captured_at (UTC "%Y-%m-%dT%H:%M:%SZ"), host (platform.node()), python {version (python
  version), implementation (lowercased), abiflags (sys.abiflags or ""), executable_kind ("venv"
  when a pyvenv.cfg sits two levels above the executable or sys.prefix differs from
  sys.base_prefix, else "system"), platform_tag}, os {name (lowercased system), distro
  (PRETTY_NAME from /etc/os-release or /usr/lib/os-release, quoting stripped; fallback
  platform.system() or "unknown"), kernel (platform.release()), libc (platform.libc_ver() as
  "name version", else "unknown")}, packages, env_keys (sorted os.environ keys), env_redacted,
  tools {"pip", "uv", "gcc" - each "<command> --version" first line via PATH lookup, 3 s
  timeout, whitespace-normalized, truncated to 200 chars, null when unavailable)}, hash.
- packages: one {"name" (PEP 503 normalized), "version", "direct": False, "installer": None,
  "wheel_tags"} per installed distribution (importlib.metadata), deduplicated by normalized
  name, sorted by name; wheel_tags reads every "*.dist-info/wheel" file of the distribution and
  collects its "Tag:" lines (sorted); unreadable metadata yields [].
- hash: "blake2b:" + blake2b(digest_size=16) hexdigest of json.dumps(stamp, sort_keys=True,
  separators=(",", ":")) computed while the hash field is still "".
- platform_tag: first of packaging.tags.sys_tags() lowercased, falling back to
  sysconfig.get_platform() with "-" and "." replaced by "_", then "unknown".
- A "_redaction_audit" key (list of leaked-name warnings) is added when redaction produced
  warnings.
- read_stamp(path) rejects non-object roots ("stamp root must be a JSON object") and mismatched
  schemas ("unsupported stamp schema: {schema}") with ValueError; stdin_stamp() applies the
  same checks to JSON from stdin ("stdin is not a supported env-stamp document").

FUNCTIONAL REQUIREMENTS - REDACTION (redact_environment)
- Inputs: the environment mapping, an allowed-name iterable (compared case-insensitively via
  uppercased keys), and the no_redact flag. Returns (redacted mapping, warning list).
- no_redact: every value becomes "[REDACTED:NO-REDACT-BUT-NOT-SERIALIZED]" and every key is
  listed as a warning (values still never serialized).
- Allowed keys: kept verbatim, except credential URLs (regex "://user:password@" shape) are
  masked to "://<masked>@".
- Every other key whose name matches the deny regex (?i)(key|token|secret|pass|cred|auth|dsn|
  url) is dropped entirely; unallowed values containing a credential URL are dropped; all
  remaining keys map to "[REDACTED]".

FUNCTIONAL REQUIREMENTS - SUBCOMMAND diff
- Positional baseline and candidate (each nargs="?"); -s/--stdin reads the candidate from stdin
  (baseline still required; usage errors: "diff requires a baseline file when --stdin is used"
  and "diff requires BASELINE and CANDIDATE stamp files"); -f/--format choices terminal,
  markdown, json (default terminal).
- Ranking (render_diff) produces ordered Change records (rank starts at 1 and increments only
  for categories with details), each compared field rendered "{label}: {old or <missing>} ->
  {new or <missing>}":
  1. interpreter/native - "Interpreter or native runtime differs": python version,
     implementation, ABI flags, executable kind, platform tag; then OS name, distribution,
     libc, kernel.
  2. binary packages - "Binary/C-extension packages differ": BINARY_PACKAGES members present in
     only one stamp ("present -> absent" for baseline-only, "absent -> present" for
     candidate-only).
  3. binary package versions - "Binary/C-extension package versions differ": "{name}: {v1} ->
     {v2}" for binary packages present in both with different versions.
  4. package presence - "Packages are absent/present": all presence flips, but the category is
     emitted only when at least one non-binary package flipped.
  5. major package change - "A package changed major version": non-binary packages whose
     leading number (regex ^[^\d]*(\d+)) differs.
  6. minor package change - "A package changed minor or patch version": non-binary packages
     changed within the same major.
  7. environment keys - "Environment variable names differ": name-only additions then removals
     from env_keys (values are never compared).
- At most MAX_DIFF_LINES (10) changes are emitted. Formats: terminal lines "{rank}.
  [{category}] {summary}: {details joined by ', '}" (colon+details omitted when empty); markdown
  "## Ranked environment differences" header then "{rank}. **{category}:** {summary}" plus
  "<br>" + joined details; json = json.dumps of the dataclass dicts (asdict) with indent=2.
  No differences in terminal mode yield "No ranked differences found.\n".

FUNCTIONAL REQUIREMENTS - SUBCOMMAND bisect
- Options: -b/--baseline (required, known-good stamp); -t/--test (required, shell command);
  -v/--venv (default ".env-stamp-venv"); -m/--max-runs (int, default 12, must be >= 1 else
  "max-runs must be at least 1" usage error); -p/--parallel (reserved flag, no effect).
- The CLI wires bisect_packages with an empty candidate dict (there is no candidate argument);
  the result JSON is printed (indent=2, trailing newline) and 0 is returned.
- bisect_packages(baseline, candidate, test_command, venv, max_runs) semantics:
  - Refusals (return {"refused": True, "reason": ...}): differing implementation or major
    version ("Cannot bisect interpreter major/minor implementation differences. Bisecting
    package sets alone would give a misleading result."); differing full version ("Cannot
    safely bisect interpreter patch/build differences. Native and Python-build differences
    require separate interpreter environments."); differing OS name/distro/kernel/libc ("OS,
    libc, distro, or kernel differs. C-level/native behaviour cannot be reliably attributed to
    package changes in a throwaway virtualenv."); no package differences ("No package
    differences exist, and package bisect requires at least one differing package.").
  - Creates the venv with "sys.executable -m venv" when missing; locates bin/python (or
    Scripts/python.exe) via find_venv_python.
  - differences = sorted package names whose version differs between the stamps. apply_and_
    test(changed_names) computes a target set (baseline version when baseline has the package,
    else mark absent), keyed by sha256 of the sorted JSON of {name: version} plus
    {"name": "__absent__"} markers; cached results are reused; otherwise install_delta runs and
    the test command executes (shell=True, cwd=Path.cwd(), 300 s timeout, success = exit 0);
    runs are capped at max_runs (RuntimeError "maximum run count reached").
  - install_delta: uninstalls absent packages ("{python} -m pip uninstall -y ...") then installs
    "name==version" requirements, preferring "uv pip install --python {python}" when uv is on
    the PATH, else "{python} -m pip install"; any nonzero exit fails the step.
  - Search: first applies the full difference set, then binary-searches the prefix length of the
    differences list (lo/hi), recording the last failing midpoint as minimal_name.
  - Returns {"refused": False, "candidate_packages": len(differences), "runs": n,
    "cache_entries": n, "minimal_name": str | None, "result": "candidate package set isolation
    could not determine a unique package"}.

FUNCTIONAL REQUIREMENTS - MAIN BEHAVIOUR
- main(argv=None) dispatches on args.command; unknown commands hit parser.error. OSError,
  ValueError, subprocess.CalledProcessError and RuntimeError print "error: {exc}" to stderr and
  return 2; KeyboardInterrupt prints "interrupted" and returns 130.
- __main__ guard: raise SystemExit(main()).

PUBLIC INTERFACE
- Change dataclass: rank: int; category: str; summary: str; details: list[str] = field(
  default_factory=list); terminal() renders the terminal line, markdown() the markdown line
  (formats above).
- Top-level functions (exact signatures):
  - _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]
  - utc_now() -> str; norm_package_name(name: str) -> str; distro_name() -> str
  - libc_string() -> str; executable_kind(executable: str) -> str
  - wheel_tags(dist: importlib.metadata.Distribution) -> list[str]
  - command_version(command: str) -> str | None
  - packages_from_venv(venv_path: Path) -> list[dict] (reads a foreign venv's distributions by
    running its Python with an inline metadata-dump script, 20 s timeout, dedup + sort, [] on
    any failure, ValueError "venv Python executable not found: {path}" when the interpreter is
    missing)
  - capture_stamp(allow_values: Iterable[str] = (), no_redact: bool = False, no_paths: bool =
    True) -> dict
  - redact_environment(env: os._Environ | dict[str, str], allowed: Iterable[str] = (),
    no_redact: bool = False) -> tuple[dict[str, str], list[str]]
  - platform_tag() -> str; sysconfig_platform() -> str
  - write_stamp(path: str | Path, stamp: dict) -> None; read_stamp(path: str | Path) -> dict;
    stdin_stamp() -> dict
  - package_map(stamp: dict) -> dict[str, str]; major_version(version: str) -> str
  - render_diff(baseline: dict, candidate: dict, fmt: str) -> str
  - find_venv_python(path: Path) -> Path
  - package_requirement_name_from_dist_info(dist_info: Path) -> str | None (reads Name: from a
    .dist-info/METADATA)
  - discover_local_wheels(directory: Path) -> dict[str, Path] (maps normalized package names to
    *.whl files under the directory by reading each wheel's METADATA; bad archives skipped)
  - cache_key(packages: dict[str, str]) -> str; run_test(test_command: str, cwd: Path) -> bool
  - install_delta(venv_python: Path, package_delta: dict[str, str], absent: set[str]) -> bool
  - bisect_packages(baseline: dict, candidate: dict, test_command: str, venv: Path, max_runs:
    int) -> dict
  - build_parser() -> argparse.ArgumentParser; main(argv: Sequence[str] | None = None) -> int
- Module constants: SCHEMA = 1; DENY_NAME = re.compile(r"(?i)(key|token|secret|pass|cred|auth|
  dsn|url)"); CREDENTIAL_URL = re.compile(r"://[^/\s:@]+:[^@\s]+@"); SAFE_VALUES = {"TZ",
  "LANG", "PYTHONHASHSEED"}; MAX_DIFF_LINES = 10; BINARY_PACKAGES = {numpy, cryptography,
  pydantic-core, lxml, pyarrow, torch, tensorflow, opencv-python, opencv-python-headless,
  polars, pillow, cffi, greenlet, psutil, regex, orjson, charset-normalizer}.

EDGE CASES & ERROR HANDLING
- Distribution metadata without a Name or with an unreadable version is skipped; duplicate
  distributions collapse to the first occurrence.
- Environment comparison is name-only by design: redacted values are not portable across hosts
  and are never diffed.
- Diff stamps with missing fields render "<missing>" rather than crashing.
- The bisect venv is created on demand and reused; per-run results are cached by content key so
  identical package sets are not reinstalled; the run cap aborts with RuntimeError (exit 2 via
  main's error handler).
- Foreign-venv inspection never activates the target environment; failures degrade to empty
  results.
- Bad stamp files, wrong schemas, and non-object roots are ValueError failures (exit 2).

NON-FUNCTIONAL
- Determinism: stamps are deterministic except captured_at and host; package lists sorted; the
  hash covers the exact serialized document; diff categories have a fixed order.
- Redaction is conservative and fail-closed: unknown keys are redacted, deny-listed and
  credential-bearing entries are dropped entirely, and --no-redact still never serializes
  values.
- Writes: only the stamp file (parents created) and the throwaway venv are written; diffs and
  bisect results go to stdout.
- Subprocess timeouts everywhere (3 s version probes, 20 s venv metadata, 300 s installs and
  tests); uv is preferred over pip when available."""

from __future__ import annotations
import argparse
from dataclasses import asdict, dataclass, field
from fnmatch import translate
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys
import sysconfig
import time
from typing import TYPE_CHECKING, Iterable, Sequence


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


SCHEMA: int = 1
DENY_NAME = re.compile(r"(?i)(key|token|secret|pass|cred|auth|dsn|url)")
CREDENTIAL_URL = re.compile(r"://[^/\s:@]+:[^@\s]+@")
SAFE_VALUES: set[str] = {"TZ", "LANG", "PYTHONHASHSEED"}
MAX_DIFF_LINES: int = 10

# Packages where binary/native behaviour is especially likely to differ.
BINARY_PACKAGES: set[str] = {
    "numpy",
    "cryptography",
    "pydantic-core",
    "lxml",
    "pyarrow",
    "torch",
    "tensorflow",
    "opencv-python",
    "opencv-python-headless",
    "polars",
    "pillow",
    "cffi",
    "greenlet",
    "psutil",
    "regex",
    "orjson",
    "charset-normalizer",
}


@dataclass
class Change:
    rank: int
    category: str
    summary: str
    details: list[str] = field(default_factory=list)

    def terminal(self) -> str:
        if self.details:
            return f"{self.rank}. [{self.category}] {self.summary}: " + ", ".join(self.details)
        return f"{self.rank}. [{self.category}] {self.summary}"

    def markdown(self) -> str:
        body = ""
        if self.details:
            body = "<br>" + ", ".join(self.details)
        return f"{self.rank}. **{self.category}:** {self.summary}{body}"


def utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def norm_package_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def distro_name() -> str:
    for path in ("/etc/os-release", "/usr/lib/os-release"):
        try:
            values: dict[str, str] = {}
            for line in Path(path).read_text(encoding="utf-8").splitlines():
                if "=" not in line:
                    continue
                key, value = line.split("=", 1)
                values[key] = value.strip().strip("\"'")
            name = values.get("PRETTY_NAME")
            if name:
                return name
        except (OSError, UnicodeDecodeError):
            continue
    return platform.system() or "unknown"


def libc_string() -> str:
    libc_ver = getattr(platform, "libc_ver", None)
    if libc_ver:
        try:
            name, version = libc_ver()
            if name and version:
                return f"{name} {version}"
        except Exception:
            pass
    return "unknown"


def executable_kind(executable: str) -> str:
    executable = os.path.abspath(executable)
    marker = Path(executable).parent.parent / "pyvenv.cfg"
    if marker.is_file():
        return "venv"
    if hasattr(sys, "base_prefix") and sys.prefix != getattr(sys, "base_prefix", sys.prefix):
        return "venv"
    return "system"


def wheel_tags(dist: importlib.metadata.Distribution) -> list[str]:
    tags: set[str] = set()
    try:
        files = getattr(dist, "files", None)
        if not files:
            return []
        wheel_paths = [f for f in files if str(f).lower().endswith(".dist-info/wheel")]
        for wheel_path in wheel_paths:
            locate = getattr(dist, "locate_file", None)
            if locate:
                wheel_file = Path(locate(wheel_path))
                if wheel_file.is_file():
                    for line in wheel_file.read_text(encoding="utf-8", errors="replace").splitlines():
                        if line.lower().startswith("tag:"):
                            tags.add(line.split(":", 1)[1].strip())
    except (OSError, UnicodeDecodeError):
        pass
    return sorted(tags)


def command_version(command: str) -> str | None:
    import subprocess

    executable = shutil.which(command)
    if not executable:
        return None
    try:
        result = subprocess.run(
            [executable, "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=3,
            check=False,
        )
        output = " ".join(result.stdout.strip().split())
        if not output:
            return None
        return output.splitlines()[0][:200]
    except (OSError, subprocess.TimeoutExpired):
        return None


def packages_from_venv(venv_path: Path) -> list[dict]:
    """
    Read distributions for an arbitrary venv without activating it.

    The Python executable in the venv is used only to normalize metadata
    availability for the target interpreter.  On this host, sys.path is
    intentionally not activated.
    """
    import subprocess

    executable = venv_path / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not executable.is_file():
        msg = f"venv Python executable not found: {executable}"
        raise ValueError(msg)

    code = r"""
import importlib.metadata as m
import json
import os
import sys

rows = []
for d in m.distributions(path=[os.path.join(sys.prefix, "lib")]):
    pass
"""
    # Resolve metadata paths using the target executable.
    try:
        result = subprocess.run(
            [
                str(executable),
                "-c",
                (
                    "import importlib.metadata as m, json, site, sys, os;"
                    "paths=[];"
                    "paths += site.getsitepackages();"
                    "paths.append(os.path.join(sys.prefix, 'Lib', 'site-packages'));"
                    "rows=[];"
                    "print(json.dumps(["
                    "{'name': d.metadata.get('Name') or d.metadata.get('name'),"
                    "'version': d.version,"
                    "'direct': False,"
                    "'installer': ('uv' if os.environ.get('UV') else None),"
                    "'tags': []}"
                    " for d in m.distributions(path=paths) if d.metadata.get('Name') or d.metadata.get('name')"
                    "]))"
                ),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=20,
            check=False,
        )
        if result.returncode == 0:
            raw = json.loads(result.stdout)
            output = []
            seen = set()
            for row in raw:
                name = row["name"]
                if not name:
                    continue
                normalized = norm_package_name(name)
                if normalized in seen:
                    continue
                seen.add(normalized)
                output.append({
                    "name": normalized,
                    "version": str(row["version"]),
                    "direct": False,
                    "installer": row["installer"],
                    "wheel_tags": [],
                })
            return sorted(output, key=lambda item: item["name"])
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        pass
    return []


def capture_stamp(allow_values: Iterable[str] = (), no_redact: bool = False, no_paths: bool = True) -> dict:
    # no_paths is intentionally enforced for installed packages.  The metadata
    # API does not expose editable path state as a version and avoids rendering
    # file:/ or editable source paths.
    distributions = list(importlib.metadata.distributions())
    packages = []
    seen = set()

    for dist in distributions:
        name = dist.metadata.get("Name")
        if not name:
            continue
        normalized = norm_package_name(name)
        if normalized in seen:
            continue
        seen.add(normalized)
        try:
            version = dist.version
        except Exception:
            continue
        if no_paths and ("/ " in str(version) or str(version).startswith(("file:", "git+", "http:", "https:", "/"))):
            continue
        packages.append({
            "name": normalized,
            "version": str(version),
            "direct": False,
            "installer": None,
            "wheel_tags": wheel_tags(dist),
        })

    packages.sort(key=lambda item: item["name"])

    # Directness is a best-effort heuristic.  Distributions do not expose a
    # reliable dependency root relationship through importlib.metadata.
    env_keys = sorted(os.environ)
    redacted, leak_warnings = redact_environment(os.environ, allowed=allow_values, no_redact=no_redact)

    stamp = {
        "schema": SCHEMA,
        "captured_at": utc_now(),
        "host": platform.node(),
        "python": {
            "version": platform.python_version(),
            "implementation": platform.python_implementation().lower(),
            "abiflags": getattr(sys, "abiflags", ""),
            "executable_kind": executable_kind(sys.executable),
            "platform_tag": platform_tag(),
        },
        "os": {
            "name": platform.system().lower(),
            "distro": distro_name(),
            "kernel": platform.release(),
            "libc": libc_string(),
        },
        "packages": packages,
        "env_keys": env_keys,
        "env_redacted": redacted,
        "tools": {"pip": command_version("pip"), "uv": command_version("uv"), "gcc": command_version("gcc")},
        "hash": "",
    }

    payload = json.dumps(stamp, sort_keys=True, separators=(",", ":")).encode()
    stamp["hash"] = "blake2b:" + hashlib.blake2b(payload, digest_size=16).hexdigest()

    if leak_warnings:
        # This is not currently emitted as data.  It is an internal safety check.
        stamp["_redaction_audit"] = leak_warnings
    return stamp


def redact_environment(
    env: os._Environ | dict[str, str], allowed: Iterable[str] = (), no_redact: bool = False
) -> tuple[dict[str, str], list[str]]:
    allowed_set = {key.upper() for key in allowed}
    redacted: dict[str, str] = {}
    warnings: list[str] = []

    for key, value in env.items():
        key_upper = key.upper()

        if no_redact:
            redacted[key] = "[REDACTED:NO-REDACT-BUT-NOT-SERIALIZED]"
            warnings.append(key)
            continue

        if key_upper in allowed_set:
            if CREDENTIAL_URL.search(value):
                redacted[key] = CREDENTIAL_URL.sub("://<masked>@", value)
            else:
                redacted[key] = value
            continue

        if DENY_NAME.search(key):
            continue
        if CREDENTIAL_URL.search(value):
            continue
        redacted[key] = "[REDACTED]"
    return redacted, warnings


def platform_tag() -> str:
    import packaging.tags

    try:
        tags = list(packaging.tags.sys_tags())
        return tags[0].lower() if tags else sysconfig_platform()
    except Exception:
        return sysconfig_platform()


def sysconfig_platform() -> str:
    try:
        return sysconfig.get_platform().replace("-", "_").replace(".", "_")
    except Exception:
        return "unknown"


def write_stamp(path: str | Path, stamp: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(stamp, indent=2, sort_keys=False, ensure_ascii=False) + "\n", encoding="utf-8")


def read_stamp(path: str | Path) -> dict:
    path = Path(path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        msg = "stamp root must be a JSON object"
        raise ValueError(msg)
    if raw.get("schema") != SCHEMA:
        msg = f"unsupported stamp schema: {raw.get('schema')}"
        raise ValueError(msg)
    return raw


def stdin_stamp() -> dict:
    raw = json.load(sys.stdin)
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        msg = "stdin is not a supported env-stamp document"
        raise ValueError(msg)
    return raw


def package_map(stamp: dict) -> dict[str, str]:
    return {
        norm_package_name(item["name"]): str(item["version"])
        for item in stamp.get("packages", [])
        if isinstance(item, dict) and item.get("name")
    }


def major_version(version: str) -> str:
    match = re.match(r"^[^\d]*(\d+)", str(version))
    return match.group(1) if match else str(version)


def render_diff(baseline: dict, candidate: dict, fmt: str) -> str:
    changes: list[Change] = []
    rank = 1

    def add(category: str, summary: str, details: list[str]) -> None:
        nonlocal rank
        if details:
            changes.append(Change(rank, category, summary, details))
            rank += 1

    # 1. Interpreter, ABI, libc and wheel/platform information.
    py_a = baseline.get("python", {})
    py_b = candidate.get("python", {})
    py_details = []
    for key, label in (
        ("version", "Python"),
        ("implementation", "implementation"),
        ("abiflags", "ABI flags"),
        ("executable_kind", "executable kind"),
        ("platform_tag", "platform tag"),
    ):
        if py_a.get(key) != py_b.get(key):
            py_details.append(f"{label}: {py_a.get(key, '<missing>')} -> {py_b.get(key, '<missing>')}")

    os_a = baseline.get("os", {})
    os_b = candidate.get("os", {})
    for key, label in (("name", "OS"), ("distro", "distribution"), ("libc", "libc"), ("kernel", "kernel")):
        if os_a.get(key) != os_b.get(key):
            py_details.append(f"{label}: {os_a.get(key, '<missing>')} -> {os_b.get(key, '<missing>')}")
    add("interpreter/native", "Interpreter or native runtime differs", py_details)

    pkg_a = package_map(baseline)
    pkg_b = package_map(candidate)

    missing_a = sorted(set(pkg_a) - set(pkg_b))
    missing_b = sorted(set(pkg_b) - set(pkg_a))
    binary_missing = [name for name in missing_a + missing_b if name in BINARY_PACKAGES]
    normal_missing = [name for name in missing_a + missing_b if name not in BINARY_PACKAGES]

    binary_details = []
    for name in missing_a:
        if name in BINARY_PACKAGES:
            binary_details.append(f"{name}: present -> absent")
    for name in missing_b:
        if name in BINARY_PACKAGES:
            binary_details.append(f"{name}: absent -> present")
    add("binary packages", "Binary/C-extension packages differ", binary_details)

    changed = sorted(set(pkg_a) & set(pkg_b))
    binary_changed = [name for name in changed if name in BINARY_PACKAGES and pkg_a[name] != pkg_b[name]]
    binary_change_details = [f"{name}: {pkg_a[name]} -> {pkg_b[name]}" for name in binary_changed]
    add("binary package versions", "Binary/C-extension package versions differ", binary_change_details)

    absent_details = [
        *(f"{name}: absent -> present" for name in missing_b),
        *(f"{name}: present -> absent" for name in missing_a),
    ]
    # Ordinary additions/removals come before major-only version changes.
    add("package presence", "Packages are absent/present", absent_details[:] if normal_missing else [])

    major_details = []
    for name in changed:
        if name in BINARY_PACKAGES:
            continue
        va = pkg_a[name]
        vb = pkg_b[name]
        if va != vb and major_version(va) != major_version(vb):
            major_details.append(f"{name}: {va} -> {vb}")
    add("major package change", "A package changed major version", major_details)

    minor_details = []
    for name in changed:
        if name in BINARY_PACKAGES:
            continue
        va = pkg_a[name]
        vb = pkg_b[name]
        if va != vb and major_version(va) == major_version(vb):
            minor_details.append(f"{name}: {va} -> {vb}")
    add("minor package change", "A package changed minor or patch version", minor_details)

    # 4. Locale, filesystem, umask and host variables.
    locale_details = []
    for key in sorted(set(os.environ) | {"LANG", "LC_ALL", "TZ", "PYTHONHASHSEED"}):
        if key not in ("LANG", "LC_ALL", "TZ", "PYTHONHASHSEED"):
            continue
    # Stamp values are not compared here: only redacted data and environment names
    # are portable.  Name-only environment differences are reported later.
    baseline_keys = set(baseline.get("env_keys", []))
    candidate_keys = set(candidate.get("env_keys", []))

    env_added = sorted(candidate_keys - baseline_keys)
    env_removed = sorted(baseline_keys - candidate_keys)
    env_details = []
    env_details.extend(f"{name}: absent -> present" for name in env_added)
    env_details.extend(f"{name}: present -> absent" for name in env_removed)
    add("environment keys", "Environment variable names differ", env_details)

    if fmt == "json":
        return json.dumps([asdict(change) for change in changes[:MAX_DIFF_LINES]], indent=2)

    if fmt == "markdown":
        lines = ["## Ranked environment differences", ""]
        for change in changes[:MAX_DIFF_LINES]:
            lines.append(change.markdown())
        return "\n".join(lines) + "\n"

    lines = []
    for change in changes[:MAX_DIFF_LINES]:
        lines.append(change.terminal())
    return "\n".join(lines) + ("\n" if lines else "No ranked differences found.\n")


def find_venv_python(path: Path) -> Path:
    candidates = (path / "bin" / "python", path / "Scripts" / "python.exe")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    msg = f"no Python executable found in venv: {path}"
    raise ValueError(msg)


def package_requirement_name_from_dist_info(dist_info: Path) -> str | None:
    metadata = dist_info / "METADATA"
    if not metadata.is_file():
        return None
    try:
        for line in metadata.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.lower().startswith("name:"):
                return norm_package_name(line.split(":", 1)[1].strip())
    except OSError:
        pass
    return None


def discover_local_wheels(directory: Path) -> dict[str, Path]:
    import zipfile

    wheels: dict[str, Path] = {}
    for wheel in _scandir_glob(directory, "*.whl", recursive=True):
        try:
            with zipfile.ZipFile(wheel) as archive:
                for info in archive.namelist():
                    if info.endswith(".dist-info/METADATA"):
                        prefix = info.rsplit("/", 1)[0]
                        data = archive.read(info).decode("utf-8", "replace")
                        for line in data.splitlines():
                            if line.lower().startswith("name:"):
                                name = norm_package_name(line.split(":", 1)[1].strip())
                                wheels[name] = wheel
                                break
        except (zipfile.BadZipFile, KeyError, OSError):
            continue
    return wheels


def cache_key(packages: dict[str, str]) -> str:
    canonical = json.dumps(sorted(packages.items()), separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def run_test(test_command: str, cwd: Path) -> bool:
    import subprocess

    try:
        result = subprocess.run(
            test_command,
            cwd=cwd,
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=300,
            check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def install_delta(venv_python: Path, package_delta: dict[str, str], absent: set[str]) -> bool:
    """
    Install package versions into the isolated venv.

    package_delta entries are name->target-version.
    absent entries are names to uninstall.
    """
    import subprocess

    if absent:
        result = subprocess.run(
            [str(venv_python), "-m", "pip", "uninstall", "-y", *sorted(absent)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            return False

    if package_delta:
        requirements = [f"{name}=={version}" for name, version in sorted(package_delta.items()) if version]
        if requirements:
            if shutil.which("uv"):
                command = ["uv", "pip", "install", "--python", str(venv_python), *requirements]
            else:
                command = [str(venv_python), "-m", "pip", "install", *requirements]
            result = subprocess.run(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=300, check=False
            )
            if result.returncode != 0:
                return False
    return True


def bisect_packages(baseline: dict, candidate: dict, test_command: str, venv: Path, max_runs: int) -> dict:
    import subprocess

    baseline_python = baseline.get("python", {})
    candidate_python = candidate.get("python", {})
    if baseline_python.get("implementation") != candidate_python.get("implementation") or major_version(
        baseline_python.get("version", "")
    ) != major_version(candidate_python.get("version", "")):
        return {
            "refused": True,
            "reason": (
                "Cannot bisect interpreter major/minor implementation differences. "
                "Bisecting package sets alone would give a misleading result."
            ),
        }

    if candidate_python.get("version") != baseline_python.get("version"):
        return {
            "refused": True,
            "reason": (
                "Cannot safely bisect interpreter patch/build differences. "
                "Native and Python-build differences require separate interpreter environments."
            ),
        }

    os_a = baseline.get("os", {})
    os_b = candidate.get("os", {})
    for key in ("name", "distro", "kernel", "libc"):
        if os_a.get(key) != os_b.get(key):
            return {
                "refused": True,
                "reason": (
                    "OS, libc, distro, or kernel differs. C-level/native behaviour cannot "
                    "be reliably attributed to package changes in a throwaway virtualenv."
                ),
            }

    baseline_packages = package_map(baseline)
    candidate_packages = package_map(candidate)
    differences = sorted(
        name
        for name in set(baseline_packages) | set(candidate_packages)
        if baseline_packages.get(name) != candidate_packages.get(name)
    )

    if not differences:
        return {
            "refused": True,
            "reason": "No package differences exist, and package bisect requires at least one differing package.",
        }

    if not venv.exists():
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)

    venv_python = find_venv_python(venv)
    # Start from candidate; each test applies a subset of package differences
    # toward the baseline package set.
    cache: dict[str, bool] = {}
    runs = 0

    def apply_and_test(changed_names: set[str]) -> bool:
        nonlocal runs
        if runs >= max_runs:
            msg = "maximum run count reached"
            raise RuntimeError(msg)

        set_delta: dict[str, str] = {}
        absent: set[str] = set()

        for name in changed_names:
            target = candidate_packages.get(name)
            baseline_value = baseline_packages.get(name)

            # The baseline/candidate swap here should be described relative to
            # the package set under test.  Candidate is the failing environment.
            if baseline_value is not None:
                set_delta[name] = baseline_value
            else:
                absent.add(name)

            if target is None:
                # Candidate lacks this package; baseline has it.
                pass

        key = cache_key(set_delta | dict.fromkeys(absent, "__absent__"))
        if key in cache:
            return cache[key]

        # Fresh test environment per bisect call.  This function makes a shared
        # throwaway venv intentionally and never runs in parallel.
        if not install_delta(venv_python, set_delta, absent):
            cache[key] = False
            return False

        runs += 1
        result = run_test(test_command, Path.cwd())
        cache[key] = result
        return result

    candidate_state = set()
    # Establish pass/fail endpoints using baseline and candidate package sets.
    if apply_and_test(set(differences)):
        baseline_result = True
    else:
        baseline_result = False

    if baseline_result:
        failing_result = run_test(test_command, Path.cwd())
    else:
        failing_result = baseline_result

    lo, hi = 0, len(differences)
    found: str | None = None
    while lo < hi and runs < max_runs:
        mid = (lo + hi) // 2
        subset = set(differences[:mid])
        result = apply_and_test(subset)
        if result:
            lo = mid + 1
        else:
            hi = mid
            found = differences[max(0, mid)]

    return {
        "refused": False,
        "candidate_packages": len(differences),
        "runs": runs,
        "cache_entries": len(cache),
        "minimal_name": found,
        "result": "candidate package set isolation could not determine a unique package",
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="env-stamp", description="Capture and compare reproducible environment fingerprints."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    capture = sub.add_parser("capture", help="Capture the current environment")
    capture.add_argument("--out", "-o", help="Write the stamp to this file")
    capture.add_argument("-n", "--no-redact", action="store_true", help="WARNING: values are not included in output")
    capture.add_argument(
        "-a", "--allow-values", default="", help="Comma-separated variable names allowed in env_redacted"
    )
    capture.add_argument("-N", "--no-paths", action="store_true", help="Strip local/file and editable paths")

    diff = sub.add_parser("diff", help="Rank differences between two stamps")
    diff.add_argument("baseline", nargs="?")
    diff.add_argument("candidate", nargs="?")
    diff.add_argument("-s", "--stdin", action="store_true", help="Read the candidate stamp from stdin")
    diff.add_argument("-f", "--format", choices=("terminal", "markdown", "json"), default="terminal")

    bisect = sub.add_parser("bisect", help="Bisect package differences")
    bisect.add_argument("-b", "--baseline", required=True, help="Known-good stamp")
    bisect.add_argument("-t", "--test", required=True, help="Shell command to run")
    bisect.add_argument("-v", "--venv", default=".env-stamp-venv", help="Throwaway virtual environment")
    bisect.add_argument("-m", "--max-runs", type=int, default=12)
    bisect.add_argument("-p", "--parallel", action="store_true", help="Reserved: axis-level parallelism only")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    import subprocess

    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "capture":
            allowed = {item.strip() for item in args.allow_values.split(",") if item.strip()}
            if args.no_redact:
                print(
                    "WARNING: --no-redact was requested. Environment values are not serialized by this implementation.",
                    file=sys.stderr,
                )

            stamp = capture_stamp(allow_values=allowed, no_redact=args.no_redact, no_paths=args.no_paths)
            rendered = json.dumps(stamp, indent=2, ensure_ascii=False) + "\n"
            if args.out:
                write_stamp(args.out, stamp)
                print(f"Wrote {args.out}")
            else:
                sys.stdout.write(rendered)
            return 0

        if args.command == "diff":
            if args.stdin:
                if not args.baseline:
                    parser.error("diff requires a baseline file when --stdin is used")
                baseline = read_stamp(args.baseline)
                candidate = stdin_stamp()
            else:
                if not args.baseline or not args.candidate:
                    parser.error("diff requires BASELINE and CANDIDATE stamp files")
                baseline = read_stamp(args.baseline)
                candidate = read_stamp(args.candidate)

            sys.stdout.write(render_diff(baseline, candidate, args.format))
            return 0

        if args.command == "bisect":
            if args.max_runs < 1:
                parser.error("--max-runs must be at least 1")
            baseline = read_stamp(args.baseline)
            result = bisect_packages(
                baseline=baseline, candidate={}, test_command=args.test, venv=Path(args.venv), max_runs=args.max_runs
            )
            sys.stdout.write(json.dumps(result, indent=2) + "\n")
            return 0

        parser.error(f"unknown command: {args.command}")
    except (OSError, ValueError, subprocess.CalledProcessError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
