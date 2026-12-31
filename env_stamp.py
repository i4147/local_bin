#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: env_stamp.py: capture, diff and bisect environment fingerprints.

PURPOSE & SCOPE
- Standalone CLI + library (shebang "#!/data/data/com.termux/files/usr/
  bin/env python", "from __future__ import annotations") named
  "env-stamp": it turns an environment into a small, redacted,
  hash-stamped JSON fingerprint, ranks the differences between two
  fingerprints, and bisects them -- rebuilding candidate environments in
  throwaway venvs and delta-debugging for the smallest change set that
  flips a test from pass to fail.
- Import guard: "if sys.version_info < (3, 12): raise SystemExit(
  'env-stamp requires Python 3.12 or newer')".
- Depends on the sibling module dh for atomic_write(path, text,
  encoding="utf-8") -- an atomic text write (temp file in the target
  directory, then os.replace); provide an equivalent helper when the
  sibling is unavailable. loguru is imported and configured at module
  import exactly as: logger.remove(); logger.add(sys.stderr,
  level=os.environ.get("LOGURU_LEVEL", "INFO"),
  format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> |
  <level>{message}</level>"). No logging calls are made.
- __version__ = "1.0.0". SCHEMA_VERSION = 1. __all__ exports exactly:
  BINARY_PACKAGES, DEFAULT_MAX_DIFF_LINES, DEFAULT_MAX_RUNS,
  ENTROPY_LIMIT, ENTROPY_MIN_LENGTH, SAFE_VALUE_KEYS, SCHEMA_VERSION,
  SENSITIVE_NAME_RE, TOKEN_PREFIX_RE, TOOL_PROBES, URL_CREDENTIALS_RE,
  BisectReport, Bisector, Candidate, Change, EnvProfile, OSInfo,
  PackageInfo, Pin, PythonInfo, Stamp, build_parser, canonicalize_name,
  capture, diff_stamps, main, mask_url_credentials, redact_env,
  render_json, render_markdown, render_terminal, shannon_entropy,
  stamp_digest.

CONSTANTS & REDACTION POLICY
- SAFE_VALUE_KEYS = frozenset({"TZ", "LANG", "PYTHONHASHSEED"}) --
  the only env-var names whose values may be recorded by default.
- SENSITIVE_NAME_RE = re.compile(r"(?i)key|token|secret|pass|cred|auth|
  dsn|url") -- a key whose NAME matches never has its value recorded.
- TOKEN_PREFIX_RE = re.compile(r"(?i)^(?:ghp_|gho_|ghu_|ghs_|ghr_|
  github_pat_|sk-|sk_|xox[bpas]-|AKIA|ASIA|AIza)") -- well-known token
  prefixes are dropped.
- URL_CREDENTIALS_RE matches, case-insensitively, "scheme://user:pass@"
  (user/pass runs excluding /, whitespace, :, @, ' and ") so passwords
  can be masked as "***" (mask_url_credentials).
- BINARY_PACKAGES = frozenset({numpy, scipy, pandas, cryptography,
  pydantic-core, lxml, pillow, brotli, zstandard, cffi, regex, psycopg2,
  pyyaml-lib, orjson, ujson, markupsafe, argon2-cffi}) -- C-extension
  packages ranked higher in diffs.
- ENTROPY_LIMIT = 4.5, ENTROPY_MIN_LENGTH = 16 -- values of at least 16
  chars with Shannon entropy >= 4.5 bits/char are dropped even under
  innocent names. TOOL_PROBES = ("pip", "uv", "gcc", "clang", "git").
  DEFAULT_MAX_DIFF_LINES = 10, DEFAULT_MAX_RUNS = 12,
  DEFAULT_TEST_TIMEOUT = 900.0. INFRA_ENV_KEYS = frozenset({PATH, HOME,
  USER, LOGNAME, TERM, SHELL, TEMP, TMP, SYSTEMROOT, COMSPEC, PATHEXT,
  SYSTEMDRIVE, WINDIR, NUMBER_OF_PROCESSORS}).
- def redact_env(environ, *, allow_values=SAFE_VALUE_KEYS, no_redact=
  False) -> (sorted names, safe values): with no_redact every value is
  recorded verbatim; otherwise a value is recorded only when its name
  is in allow_values, its name does not match SENSITIVE_NAME_RE, the
  value does not start with a token prefix, and it is not a
  high-entropy blob; survivors get URL passwords masked.
- def shannon_entropy(value) -> bits per char (0.0 for empty).
  def canonicalize_name(name): PEP 503 (re.sub(r"[-_.]+", "-", name).
  lower().strip()).

CLI SURFACE (build_parser() -> argparse.ArgumentParser, description
"Reproducible environment fingerprints: capture, diff, bisect.")
- "-v/--version": action="version", version="%(prog)s {__version__}".
  Subparsers use dest="command"; every subparser set_defaults(handler=
  <command handler>).
- capture: "--out/-o" type=Path default None "write the stamp JSON to
  this file (default: stdout)"; "-V/--venv" type=Path "fingerprint the
  packages of this venv without activating it"; "-a/--allow-values"
  default "LANG,PYTHONHASHSEED,TZ" (comma-separated env names whose
  values may be recorded; replaces the default); "-n/--no-redact"
  store_true "record ALL env values (prints a warning; do not share the
  file)"; "-N/--no-paths" store_true "strip editable/file:// package
  origins (leak safety)"; "-O/--no-tools" store_true "skip probing
  external tool versions (pip/uv/gcc/...)"; "--quiet/-q" store_true.
- diff: positional "baseline"; "suspect" nargs="?" default None ("path
  to the suspect (broken) stamp JSON, or '-' for stdin"); "-s/--stdin"
  store_true "read the suspect stamp from stdin"; "-f/--format"
  choices=["terminal", "markdown", "json"] default "terminal";
  "-A/--all" store_true "show every change, not just the top 10";
  "-m/--max-lines" type=int default 10 "truncate to N lines".
- bisect: "-b/--baseline" required "stamp of the environment where the
  test passes"; "-t/--test" required "shell command; exit code 0 = PASS,
  anything else = FAIL"; "-e/--venv" type=Path "suspect venv to compare
  against (default: current environment)"; "-p/--python" "interpreter
  used to build candidate venvs (default: running python)"; "-F/
  --find-links" action="append" metavar="DIR" "local wheel directory;
  repeatable; implies --no-index (offline mode)"; "-M/--max-runs"
  type=int default 12 "cap on test executions"; "-T/--timeout"
  type=float default 900 "per-test timeout in seconds (default: 900)";
  "-w/--workdir" type=Path "where throwaway venvs live (default: a
  fresh temp dir)"; "-P/--parallel" store_true "run axis-level probes
  concurrently (each in its own venv)"; "-r/--force-pip" store_true
  "use pip even when uv is available"; "-k/--keep" store_true "keep
  throwaway venvs for inspection"; "-E/--verbose" store_true "show tail
  of the failing test output"; "--quiet/-q" store_true.
- main(argv=None) -> int: parse and call args.handler(args); catch
  (OSError, ValueError, RuntimeError, subprocess.SubprocessError),
  print "env-stamp: error: {exc}" to stderr and return 2. Guard:
  "if __name__ == '__main__': raise SystemExit(main())".

EXIT CODES
- capture: 0 ok, 2 error. diff: 0 identical, 1 differences found, 2
  error. bisect (BisectReport._EXIT_CODES): found 0, interaction 0,
  not-found 1, refused 2, baseline-fails 3, budget-exhausted 4, error 5.

CAPTURE (library + command)
- def capture(*, venv=None, environ=None, allow_values=SAFE_VALUE_KEYS,
  no_redact=False, no_paths=False, with_tools=True) -> Stamp: venv is a
  path to a virtual environment fingerprinted on disk (never
  activated); environ defaults to os.environ; packages come from
  _iter_dists(venv_dir); the stamp is Stamp.build(...) with python info
  (probed for venvs), os info, redacted env, and tool versions when
  with_tools.
- _cmd_capture: --no-redact prints a WARNING to stderr ("WARNING:
  --no-redact disables redaction: ALL environment variable VALUES will
  be recorded.\n         Do not share the resulting file."). Output:
  stamp.to_json() printed to stdout, or written with parent-dir
  creation via atomic_write(args.out, text + "\n", encoding="utf-8");
  unless --quiet, stderr summary "wrote {out} ({n} packages, {k} env
  names, {s} safe values, {hash[:26]}...)". Returns 0.

STAMP SCHEMA & SERIALIZATION
- Frozen dataclasses: PythonInfo(version, implementation, abiflags,
  executable_kind, platform_tag); OSInfo(name, distro, kernel, libc,
  locale="", fs_case_sensitive=True, umask="0o022"); PackageInfo(name,
  version, direct=False, installer="", wheel_tag="", origin=""); Stamp(
  schema, captured_at, host, python, os, packages, env_keys,
  env_redacted, tools, hash); Change(axis, rank, kind, name, detail,
  severity=0); Pin(name, version) with spec() -> "name==version";
  EnvProfile(mode="baseline", unset=frozenset(), overrides=());
  Candidate(packages, interpreter, env=EnvProfile("baseline"),
  channel="main").
- Stamp.build(...): sorts packages by name and env_keys, computes the
  semantic hash, defaults host to platform.node() or "unknown" and
  captured_at to the current UTC time in "YYYY-MM-DDTHH:MM:SSZ" form.
- def stamp_digest(stamp Mapping) -> str: "blake2b:" + blake2b hexdigest
  (digest_size=16) of json.dumps(payload, sort_keys=True,
  separators=(",", ":"), ensure_ascii=True) where payload is the
  mapping minus "hash", "captured_at", "host" -- two captures of the
  same environment hash identically.
- Stamp.to_dict emits keys in order schema, captured_at, host, python,
  os, packages, env_keys, env_redacted, tools, hash; to_json is
  json.dumps(..., indent=2, ensure_ascii=True) without a trailing
  newline. Stamp.from_dict(data, verify=True) rebuilds a stamp,
  ignoring unknown keys, defaulting missing optional fields, and
  raising ValueError with exactly these messages: "stamp is missing
  required key: {exc}", "unsupported stamp schema {n} (expected 1)",
  "malformed stamp section: {exc}", and (when verify) "stamp hash
  mismatch -- the file is corrupted or was tampered with".
- _load_stamp(source, stdin=False): json from stdin or the file path;
  always Stamp.from_dict(..., verify=True).

ENVIRONMENT PROBES
- _now_iso(): datetime.now(UTC).isoformat(timespec="seconds").replace(
  "+00:00", "Z"). _version_tuple(version): tuple(int(x) for x in
  re.findall(r"\d+", version)) or (0,). _version_change_scope(a, b):
  compare zero-padded tuples; "major"/"minor"/"patch" by the first
  differing position, "same" when numerically equal.
- _run_quiet(cmd, timeout=10.0): subprocess.run capturing combined
  output; None on OSError/SubprocessError.
- _abiflags(): sys.abiflags, else parsed from the EXT_SUFFIX config var
  (r"cpython-\d+([a-z]+)-"). _executable_kind(): "venv" when
  sys.prefix has pyvenv.cfg, "conda" when CONDA_PREFIX is set or the
  prefix path mentions conda, "other" when prefix != base_prefix, else
  "system".
- _libc_string (memoised): platform.libc_ver() -> "glibc 2.39" style;
  else "musl X.Y" parsed from "ldd --version" output; else "unknown".
- _platform_tag(): "macosx_{ver}_{machine}" on darwin; "manylinux_X_Y_
  {machine}" for glibc X.Y; "musllinux_X_Y_{machine}" for musl; else
  sysconfig.get_platform() lowercased with "-" and "." replaced by "_";
  any failure -> "unknown".
- _python_info_for(venv_dir): for a venv, run its python with -c on a
  probe printing JSON (version, implementation, abiflags; timeout 30s);
  kind "venv" when pyvenv.cfg exists, else "unknown"; failures fall
  back to the running interpreter's info with kind "unknown".
- _os_info(): name mapped from sys.platform (win32 -> "windows",
  darwin -> "macos"), distro from /etc/os-release (NAME + VERSION_ID;
  darwin -> "macOS {ver}"; win32 -> "windows {ver}"; else "unknown"),
  kernel = platform.release() or "unknown", libc, locale (LC_ALL, then
  LC_CTYPE, then LANG, then locale.getlocale()[0], else ""),
  fs_case_sensitive (temp-dir probe of "EnVsTaMpPrObE" vs lowercase;
  OSError fallback: not darwin and os.name != "nt"), umask read via
  os.umask(0o022) and restored, formatted "0o{current:03o}".
- _venv_bin(venv_dir, name="python"): bin/ then Scripts/ (".exe" on
  nt). _site_packages(venv_dir): the dir itself when named
  site-packages, else _scandir_glob over "lib/python*/site-packages"
  and "Lib/site-packages". _iter_dists(venv_dir):
  importlib.metadata.distributions() for the running env, or
  distributions(path=[...]) for a venv; ValueError("no site-packages
  directory found under {venv_dir}") when a venv has none.
- _package_infos(dists, no_paths): PEP 503 names; direct = not required
  by any other installed distribution (Requires-Dist names, extra-only
  markers ignored); installer from the INSTALLER file (stripped);
  wheel_tag = comma-joined "Tag:" values from the WHEEL file; origin
  "editable:{url}" / "direct:{url}" from direct_url.json (URL
  credentials masked), "" when no_paths; sorted by name.
- _tool_versions(venv_dir=None): the venv's own pip (when given) beats
  the PATH pip; every TOOL_PROBES executable found via shutil.which is
  run with "--version" and its version parsed with r"\d+(?:\.\d+)+".
- _scandir_glob(root, pattern, *, recursive=False): drop-in
  replacement for Path.glob()/Path.rglob() (fnmatch components,
  whole-component "**", dotfiles matched, no descent into symlinked
  directories) built on os.scandir.

DIFF ENGINE & RENDERERS
- def diff_stamps(a: Stamp, b: Stamp) -> list[Change] (baseline a,
  suspect b), sorted by (rank, -severity, name, detail):
  - rank 1: python version change (kind major/minor/patch; severity
    30/20/10), implementation (25), abiflags (5), platform_tag (8),
    libc (15; skipped when either side is "unknown").
  - rank 2: packages present in only one stamp ("{name} {version}
    present only in baseline|suspect", binary packages get severity 10
    and a " (binary/C-extension)" suffix); same version with a
    different wheel tag ("{name} {v}: same version, different wheel
    ({x} vs {y})", kind "wheel-tag", severity 5).
  - rank 3: package version changes ("{name} {x} -> {y} ({scope})",
    severity major 3 / minor 2 / else 1), distro (2), kernel (1).
  - rank 4: locale (3), filesystem case-sensitivity (4), umask (3),
    changed safe env values (kind "value", severity 2, detail
    "{key}: {a} -> {b}"), tool version changes (severity 1).
  - rank 5: env-var names present in only one stamp, aggregated as
    "env:+" / "env:-" with detail "{n} env-var name(s) {present only in
    suspect|present only in baseline}: {first 8 comma-joined}{ (+k
    more)}  [names only, values never recorded]".
- render_terminal(changes, max_lines=10, header=None): optional header
  and blank line; empty -> "No differences: the two stamps describe
  equivalent environments."; rows "[{rank}] {axis:<12} {name:<20}
  {detail}"; truncated tail "... and {n} more (ranked lower; use --all
  to show)". render_markdown: empty -> "_No differences between the two
  environment stamps._"; else "**{n} environment difference(s)** (rank
  1 = most likely relevant):" and rows "- `[{rank}]` **{axis}** {name}
  -- {detail}", tail "- _... {n} more (lower relevance)_". render_json:
  json.dumps([asdict(c) ...], indent=2, ensure_ascii=True).
- _cmd_diff: load and hash-verify both stamps; "--stdin" plus a suspect
  file -> "env-stamp: error: --stdin cannot be combined with a second
  file" (return 2); suspect "-" reads stdin; no suspect -> "env-stamp:
  error: expected two stamp files (or --stdin)" (return 2). Render per
  --format (terminal header "env-stamp diff: {baseline} vs {suspect or
  '<stdin>'}"); return 1 when there are changes else 0.

BISECTION
- Atomic transitions (_Atomic(axis, kind, name, payload)): packages ->
  add-pkg/remove-pkg/change-pkg (payload = suspect version); env ->
  set-env (payload = suspect value) / unset-env. _env_items reports
  blind spots: suspect-only keys whose values were never captured are
  noted, not replayed. _pins_from_stamp pins name==version and notes
  non-reproducible origins ("{name}: installed from {origin}; bisect
  pins it as {name}=={version} instead (origin not reproducible)").
- class Bisector(test_cmd, baseline, suspect, python_bin=None,
  find_links=(), max_runs=12, timeout=900.0, workdir=None, keep=False,
  prefer_uv=True, parallel=False, quiet=False); keyword-only. Raises
  ValueError("test_cmd must be a non-empty shell command") and
  ValueError("max_runs must be >= 2 (baseline verify + at least one
  probe)"). workdir defaults to tempfile.mkdtemp(prefix=
  "env-stamp-bisect-"); uv is preferred when on PATH and prefer_uv.
- run() may be called exactly once (RuntimeError "Bisector.run() may
  only be called once"); throwaway venvs are removed afterwards unless
  keep. Outcomes: refused (system-level difference), baseline-fails,
  found, interaction, not-found, budget-exhausted.
- _run_inner: refusal reasons -- interpreter implementation differs,
  interpreter major.minor differs ("only patch-level differences can be
  bisected"), C library differs, OS differs -> BisectReport("refused")
  with the reasons as notes. Reconstruct the baseline pins and verify
  the test passes there (else "baseline-fails" with a note). Probe one
  axis at a time: packages (suspect pins), env (live environment,
  EnvProfile("current"), only when env keys or safe values differ),
  interpreter (only when a matching pythonX.Y is on PATH via
  _locate_interpreter; otherwise noted as untestable). --parallel runs
  the axis probes concurrently (ThreadPoolExecutor, one venv channel
  each); within-axis minimisation is always sequential on a shared
  venv. A failing axis is delta-debugged (_ddmin) to the minimal change
  set; the interpreter axis yields a single rank-1 Change. When no
  single axis reproduces, the combined candidate (suspect pins + live
  env) is tested and, if it fails, the combined item set is minimised
  to an "interaction" report; passing everything yields "not-found"
  with a note about untracked state (cwd, files, system libraries,
  randomness) or flakiness.
- _run_test(cand): results cached by a blake2b key over (test command,
  interpreter, sorted package specs, env mode/unset/overrides); cache
  hits are free; exceeding max_runs raises _BudgetExhausted. The venv
  for a channel is created once (venv.create(with_pip=not use_uv)) and
  synced to exactly the candidate pins (installs use --no-deps, plus
  --no-index --find-links when find_links directories are given;
  uninstalls use -y under pip; the package manager runs with a 600 s
  timeout and its failure raises RuntimeError("package operation
  failed ({args} ...):\n{tail of 1500 chars}"). The test runs via
  subprocess with shell=True and the candidate env; exit code 0 means
  PASS; timeouts count as FAIL and are noted; failing output (last
  2000 chars) is kept for --verbose. Progress lines "[run {n}/{max}]
  channel={ch} pins={k} env={mode} -> PASS|FAIL ({elapsed:.1f}s)" go to
  stderr unless quiet.
- _child_env(profile, venv_dir): mode "current" inherits os.environ;
  otherwise the baseline surface is reconstructed -- only keys named in
  the baseline stamp or INFRA_ENV_KEYS are taken from os.environ, then
  the baseline's safe values are overlaid -- and the profile's
  unset/override transitions are applied. PYTHONPATH, PYTHONHOME and
  __PYVENV_LAUNCHER__ are always removed; the venv's bin dir is
  prepended to PATH and VIRTUAL_ENV is set.
- _ddmin(items, base_pins, base_profile): classic delta-debugging with
  contiguous chunks (_partition): shrink to the first failing chunk
  (granularity resets to 2), else drop the chunk whose complement
  fails (granularity decreases), else grow the granularity (capped at
  len(work)); stops at granularity >= len(work); budget exhaustion
  re-raises _BudgetExhausted with the current best set as "partial".
- class BisectReport(outcome, culprits, runs_used, cache_hits, max_runs,
  notes, failing_output=""): exit_code property per the table above;
  render(verbose) prints "env-stamp bisect: {TITLE}" (CULPRIT FOUND /
  INTERACTION FOUND / NO CULPRIT ISOLATED / REFUSED (system-level
  difference) / BASELINE FAILS / RUN BUDGET EXHAUSTED / ERROR), refusal
  reasons as "  - {note}" plus the hint "  hint: compare the stamps
  with `env-stamp diff` instead; rebuilding OS images / system
  libraries is out of scope.", culprit lines "  culprit [{rank}]
  {axis}: {detail}", "  test runs: {r}/{m}   cache hits: {c}", notes as
  "  note: {n}", and with --verbose the last 12 lines of the failing
  output prefixed "    | ".
- _cmd_bisect: load the baseline; unless quiet print "capturing suspect
  environment{ (from {venv})} ..." to stderr; capture the suspect
  (venv when -e given); build and run the Bisector (prefer_uv = not
  --force-pip); print report.render(verbose=args.verbose); return
  report.exit_code.

EDGE CASES & ERROR HANDLING
- Stamp files are always hash-verified on load; tampering or corruption
  is a ValueError (CLI exit 2). Missing files and malformed JSON are
  caught by main's handler (exit 2).
- Env-var values are never recorded unless allow-listed and non-
  sensitive; --no-redact is explicit and prints a warning.
- Bisect never activates a venv and never contacts a package index when
  --find-links is given (offline mode). Nothing is uploaded.
- Test timeouts count as FAIL; the run budget is hard-capped at
  --max-runs (cache hits are free).
- A baseline that already fails is reported as "baseline-fails" rather
  than bisected.

NON-FUNCTIONAL
- Deterministic stamps: semantic hashing ignores captured_at and host;
  packages and env keys are sorted.
- Test results cached per candidate; runs_used counts only real
  subprocess executions.
- Parallelism is limited to the axis-level probes (thread pool); state
  shared by threads is guarded by a lock.
- All file writes are atomic (dh.atomic_write); subprocess timeouts:
  tools 10 s, libc probe 5 s, venv python probe 30 s, installer 600 s,
  tests --timeout (default 900 s)."""

from __future__ import annotations
import argparse
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from fnmatch import translate
import hashlib
from importlib.metadata import Distribution, distributions
import json
import locale
import math
import os
from pathlib import Path
import platform
import re
import shutil
import sys
import sysconfig
import threading
import time
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar

from dh import atomic_write
from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence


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
        msg_0 = "Non-relative patterns are unsupported"
        raise NotImplementedError(msg_0)
    parts = [part for part in pattern.split("/") if part and part != "."]
    if pattern and pattern.endswith("/"):
        parts.append("")
    if recursive:
        parts.insert(0, "**")
    elif not pattern:
        msg_0 = f"Unacceptable pattern: {pattern!r}"
        raise ValueError(msg_0)
    for part in parts:
        if part not in ("", "**") and "**" in part:
            msg_0 = "Invalid pattern: '**' can only be an entire path component"
            raise ValueError(msg_0)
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


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

if sys.version_info < (3, 12):  # pragma: no cover - exercised only on old pythons
    msg = "env-stamp requires Python 3.12 or newer"
    raise SystemExit(msg)
__version__: str = "1.0.0"
__all__: list[str] = [
    "BINARY_PACKAGES",
    "DEFAULT_MAX_DIFF_LINES",
    "DEFAULT_MAX_RUNS",
    "ENTROPY_LIMIT",
    "ENTROPY_MIN_LENGTH",
    "SAFE_VALUE_KEYS",
    "SCHEMA_VERSION",
    "SENSITIVE_NAME_RE",
    "TOKEN_PREFIX_RE",
    "TOOL_PROBES",
    "URL_CREDENTIALS_RE",
    "BisectReport",
    "Bisector",
    "Candidate",
    "Change",
    "EnvProfile",
    "OSInfo",
    "PackageInfo",
    "Pin",
    "PythonInfo",
    "Stamp",
    "build_parser",
    "canonicalize_name",
    "capture",
    "diff_stamps",
    "main",
    "mask_url_credentials",
    "redact_env",
    "render_json",
    "render_markdown",
    "render_terminal",
    "shannon_entropy",
    "stamp_digest",
]
SCHEMA_VERSION: int = 1
SAFE_VALUE_KEYS: frozenset[str] = frozenset({"TZ", "LANG", "PYTHONHASHSEED"})
SENSITIVE_NAME_RE = re.compile(r"(?i)key|token|secret|pass|cred|auth|dsn|url")
URL_CREDENTIALS_RE = re.compile(r"(?i)([a-z][a-z0-9+.\-]*://)([^/\s:@'\"]+):([^/\s@'\"]+)@")
TOKEN_PREFIX_RE = re.compile(r"(?i)^(?:ghp_|gho_|ghu_|ghs_|ghr_|github_pat_|sk-|sk_|xox[bpas]-|AKIA|ASIA|AIza)")
BINARY_PACKAGES: frozenset[str] = frozenset({
    "numpy",
    "scipy",
    "pandas",
    "cryptography",
    "pydantic-core",
    "lxml",
    "pillow",
    "brotli",
    "zstandard",
    "cffi",
    "regex",
    "psycopg2",
    "pyyaml-lib",
    "orjson",
    "ujson",
    "markupsafe",
    "argon2-cffi",
})
ENTROPY_LIMIT: float = 4.5
ENTROPY_MIN_LENGTH: int = 16
TOOL_PROBES: tuple[str, ...] = ("pip", "uv", "gcc", "clang", "git")
DEFAULT_MAX_DIFF_LINES: int = 10
DEFAULT_MAX_RUNS: int = 12
DEFAULT_TEST_TIMEOUT: float = 900.0
INFRA_ENV_KEYS: frozenset[str] = frozenset({
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "TERM",
    "SHELL",
    "TEMP",
    "TMP",
    "SYSTEMROOT",
    "COMSPEC",
    "PATHEXT",
    "SYSTEMDRIVE",
    "WINDIR",
    "NUMBER_OF_PROCESSORS",
})
_T = TypeVar("_T")


def canonicalize_name(name: str) -> str:
    """Normalise a distribution name per PEP 503 (``Foo_Bar.baz`` -> ``foo-bar-baz``)."""
    return re.sub(r"[-_.]+", "-", name).lower().strip()


def _now_iso() -> str:
    """Current UTC time in ``2026-11-09T14:02:11Z`` form."""
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _version_tuple(version: str) -> tuple[int, ...]:
    """Numeric components of a version string (``3.12.7rc1`` -> ``(3, 12, 7, 1)``)."""
    return tuple(int(piece) for piece in re.findall(r"\d+", version)) or (0,)


def _version_change_scope(a: str, b: str) -> str:
    """Classify how two versions differ: ``major``, ``minor`` or ``patch``.

    Returns ``"same"`` when the numeric parts are equal (e.g. differing only
    in a local version suffix).
    """
    ta, tb = _version_tuple(a), _version_tuple(b)
    n = max(len(ta), len(tb))
    ta, tb = ta + (0,) * (n - len(ta)), tb + (0,) * (n - len(tb))
    scopes = ("major", "minor", "patch")
    for i, scope in enumerate(scopes[: min(n, len(scopes))]):
        if ta[i] != tb[i]:
            return scope
    return "same"


def _run_quiet(cmd: Sequence[str], timeout: float = 10.0) -> str | None:
    """Run ``cmd`` capturing combined output; return it, or ``None`` on failure."""
    import subprocess

    try:
        proc = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return (proc.stdout or "") + (proc.stderr or "")


def _partition(items: list[_T], n: int) -> list[list[_T]]:
    """Split ``items`` into at most ``n`` contiguous, near-equal chunks."""
    n = max(1, min(n, len(items)))
    size, rem = divmod(len(items), n)
    out: list[list[_T]] = []
    at = 0
    for i in range(n):
        end = at + size + (1 if i < rem else 0)
        out.append(items[at:end])
        at = end
    return out


def shannon_entropy(value: str) -> float:
    """Shannon entropy of ``value`` in bits per character (0.0 for empty)."""
    if not value:
        return 0.0
    counts: dict[str, int] = {}
    for ch in value:
        counts[ch] = counts.get(ch, 0) + 1
    n = len(value)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


def mask_url_credentials(value: str) -> str:
    """Mask passwords inside ``scheme://user:pass@host`` URLs as ``***``.

    Example: ``postgres://ci:pencil@db/x`` -> ``postgres://ci:***@db/x``.
    """
    return URL_CREDENTIALS_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}:***@", value)


def redact_env(
    environ: Mapping[str, str], *, allow_values: Iterable[str] = SAFE_VALUE_KEYS, no_redact: bool = False
) -> tuple[list[str], dict[str, str]]:
    """Split ``environ`` into ``(all names, safe values)``.

    The returned names list is always complete and sorted; it is safe to
    publish.  The values mapping only ever contains entries for keys that:

    * appear in ``allow_values`` (default :data:`SAFE_VALUE_KEYS`), AND
    * do **not** match :data:`SENSITIVE_NAME_RE`, AND
    * do not start with a well-known token prefix, AND
    * are not high-entropy blobs (>= :data:`ENTROPY_LIMIT` bits/char over
      >= :data:`ENTROPY_MIN_LENGTH` characters),

    and any value that does survive has embedded URL passwords masked by
    :func:`mask_url_credentials`.

    Args:
        environ: mapping to redact (e.g. ``os.environ``).
        allow_values: names whose values may be recorded once they pass the
            deny-list and entropy checks.  Replaces the default allow-list.
        no_redact: disable redaction entirely and record every value
            verbatim.  The CLI requires an explicit ``--no-redact`` flag and
            prints a warning; the library caller is trusted to know better.

    Returns:
        ``(sorted_names, safe_values)``.
    """
    names = sorted(environ)
    if no_redact:
        return names, {name: environ[name] for name in names}
    allowed = set(allow_values)
    safe: dict[str, str] = {}
    for name in names:
        value = environ[name]
        if name not in allowed:
            continue
        if SENSITIVE_NAME_RE.search(name):
            continue
        if TOKEN_PREFIX_RE.match(value):
            continue
        if len(value) >= ENTROPY_MIN_LENGTH and shannon_entropy(value) >= ENTROPY_LIMIT:
            continue
        safe[name] = mask_url_credentials(value)
    return names, safe


@dataclass(frozen=True)
class PythonInfo:
    """Interpreter facts (rank-1 signals in :func:`diff_stamps`)."""

    version: str
    """``platform.python_version()`` e.g. ``"3.12.7"``."""
    implementation: str
    """``"cpython"``, ``"pypy"`` ... lower-cased."""
    abiflags: str
    """``sys.abiflags`` (``""``, ``"d"``, ``"t"`` ...), best effort."""
    executable_kind: str
    """``"venv"``, ``"conda"``, ``"system"`` or ``"unknown"``."""
    platform_tag: str
    """Best-effort wheel platform tag, e.g. ``manylinux_2_39_x86_64``."""


@dataclass(frozen=True)
class OSInfo:
    """Operating-system facts.  ``libc`` is a rank-1 diff signal."""

    name: str
    distro: str
    kernel: str
    libc: str
    locale: str = ""
    fs_case_sensitive: bool = True
    umask: str = "0o022"


@dataclass(frozen=True)
class PackageInfo:
    """One installed distribution."""

    name: str
    """PEP 503 canonicalised distribution name."""
    version: str
    direct: bool = False
    """True when no other installed distribution requires it (top-level)."""
    installer: str = ""
    """Contents of the dist-info ``INSTALLER`` file (``pip``, ``uv``, ...)."""
    wheel_tag: str = ""
    """Best-effort ``Tag:`` lines from the dist-info ``WHEEL`` file."""
    origin: str = ""
    """``"editable:<url>"`` / ``"direct:<url>"`` from ``direct_url.json``.

    Recorded by default (useful for reproducing), stripped by ``--no-paths``
    because local paths can leak usernames."""


@dataclass(frozen=True)
class Stamp:
    """A complete, redacted environment fingerprint (schema 1)."""

    schema: int
    captured_at: str
    host: str
    python: PythonInfo
    os: OSInfo
    packages: list[PackageInfo]
    env_keys: list[str]
    env_redacted: dict[str, str]
    tools: dict[str, str]
    hash: str

    @classmethod
    def build(
        cls,
        *,
        python: PythonInfo,
        os: OSInfo,
        packages: Sequence[PackageInfo],
        env_keys: Sequence[str],
        env_redacted: Mapping[str, str],
        tools: Mapping[str, str],
        host: str | None = None,
        captured_at: str | None = None,
    ) -> Stamp:
        """Assemble a :class:`Stamp`, computing its semantic hash.

        Packages are sorted by name and env names sorted, so equal
        environments always produce equal hashes.
        """
        core = cls._core_dict(
            python=python, os=os, packages=packages, env_keys=env_keys, env_redacted=env_redacted, tools=tools
        )
        return cls(
            schema=SCHEMA_VERSION,
            captured_at=captured_at or _now_iso(),
            host=host if host is not None else (platform.node() or "unknown"),
            python=python,
            os=os,
            packages=sorted(packages, key=lambda p: p.name),
            env_keys=sorted(env_keys),
            env_redacted=dict(env_redacted),
            tools=dict(tools),
            hash=stamp_digest(core),
        )

    @staticmethod
    def _core_dict(
        *,
        python: PythonInfo,
        os: OSInfo,
        packages: Sequence[PackageInfo],
        env_keys: Sequence[str],
        env_redacted: Mapping[str, str],
        tools: Mapping[str, str],
    ) -> dict[str, Any]:
        """The hash-covered subset of a stamp (everything but time/host/hash)."""
        return {
            "schema": SCHEMA_VERSION,
            "python": asdict(python),
            "os": asdict(os),
            "packages": sorted((asdict(p) for p in packages), key=lambda d: d["name"]),
            "env_keys": sorted(env_keys),
            "env_redacted": dict(sorted(env_redacted.items())),
            "tools": dict(sorted(tools.items())),
        }

    def to_dict(self) -> dict[str, Any]:
        """Plain (JSON-ready) dict in the documented schema-1 key order."""
        return {
            "schema": self.schema,
            "captured_at": self.captured_at,
            "host": self.host,
            "python": asdict(self.python),
            "os": asdict(self.os),
            "packages": [asdict(p) for p in self.packages],
            "env_keys": list(self.env_keys),
            "env_redacted": dict(self.env_redacted),
            "tools": dict(self.tools),
            "hash": self.hash,
        }

    def to_json(self) -> str:
        """Pretty JSON text of :meth:`to_dict` (no trailing newline)."""
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=True)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], *, verify: bool = True) -> Stamp:
        """Rebuild a :class:`Stamp` from a decoded JSON mapping.

        Args:
            data: mapping as produced by :meth:`to_dict`.  Unknown extra keys
                are ignored for forward compatibility.
            verify: recompute the semantic hash and raise :class:`ValueError`
                on mismatch (tamper/corruption detection).

        Raises:
            ValueError: on missing keys, unsupported schema, or hash mismatch.
        """
        try:
            schema = int(data["schema"])  # type: ignore[arg-type]
            py_raw = data["python"]  # type: ignore[index]
            os_raw = data["os"]  # type: ignore[index]
        except (KeyError, TypeError) as exc:
            msg = f"stamp is missing required key: {exc}"
            raise ValueError(msg) from None
        if schema != SCHEMA_VERSION:
            msg = f"unsupported stamp schema {schema} (expected {SCHEMA_VERSION})"
            raise ValueError(msg)
        try:
            python = PythonInfo(
                version=str(py_raw["version"]),
                implementation=str(py_raw["implementation"]),
                abiflags=str(py_raw["abiflags"]),
                executable_kind=str(py_raw["executable_kind"]),
                platform_tag=str(py_raw["platform_tag"]),
            )
            os_info = OSInfo(
                name=str(os_raw["name"]),
                distro=str(os_raw["distro"]),
                kernel=str(os_raw["kernel"]),
                libc=str(os_raw["libc"]),
                locale=str(os_raw.get("locale", "")),
                fs_case_sensitive=bool(os_raw.get("fs_case_sensitive", True)),
                umask=str(os_raw.get("umask", "0o022")),
            )
            # type: ignore[union-attr]
            packages = [
                PackageInfo(
                    name=str(p["name"]),
                    version=str(p["version"]),
                    direct=bool(p.get("direct", False)),
                    installer=str(p.get("installer", "")),
                    wheel_tag=str(p.get("wheel_tag", "")),
                    origin=str(p.get("origin", "")),
                )
                for p in data.get("packages", [])
            ]
            # type: ignore[union-attr]
            # type: ignore[union-attr]
            # type: ignore[union-attr]
            stamp = cls(
                schema=schema,
                captured_at=str(data.get("captured_at", "")),
                host=str(data.get("host", "unknown")),
                python=python,
                os=os_info,
                packages=packages,
                env_keys=[str(k) for k in data.get("env_keys", [])],
                env_redacted={str(k): str(v) for k, v in data.get("env_redacted", {}).items()},
                tools={str(k): str(v) for k, v in data.get("tools", {}).items()},
                hash=str(data.get("hash", "")),
            )
        except (KeyError, TypeError) as exc:
            msg = f"malformed stamp section: {exc}"
            raise ValueError(msg) from None
        if verify and stamp_digest(data) != stamp.hash:
            msg = "stamp hash mismatch -- the file is corrupted or was tampered with"
            raise ValueError(msg)
        return stamp


def stamp_digest(stamp: Mapping[str, Any]) -> str:
    """BLAKE2b digest over a stamp's *semantic* content.

    Everything except ``captured_at``, ``host`` and ``hash`` participates,
    so two captures of the same environment (possibly taken at different
    times or on different hosts) hash identically.  The canonical form is
    ``json.dumps(..., sort_keys=True, separators=(",", ":"))``.
    """
    payload = {k: v for k, v in stamp.items() if k not in ("hash", "captured_at", "host")}
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return "blake2b:" + hashlib.blake2b(blob.encode("utf-8"), digest_size=16).hexdigest()


_REQ_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_PY_PROBE: str = (
    "import json,platform,sys;"
    "print(json.dumps({'version':platform.python_version(),"
    "'implementation':platform.python_implementation().lower(),"
    "'abiflags':getattr(sys,'abiflags','')}))"
)


def _abiflags() -> str:
    """``sys.abiflags`` when defined, else derived from ``EXT_SUFFIX``."""
    abiflags = getattr(sys, "abiflags", None)
    if abiflags is not None:
        return abiflags
    ext = sysconfig.get_config_var("EXT_SUFFIX") or ""
    m = re.search(r"cpython-\d+([a-z]+)-", ext)
    return m.group(1) if m else ""


def _executable_kind() -> str:
    """Classify where the running interpreter lives."""
    prefix = Path(sys.prefix)
    if (prefix / "pyvenv.cfg").exists():
        return "venv"
    if os.environ.get("CONDA_PREFIX") or "conda" in prefix.as_posix().lower():
        return "conda"
    if sys.prefix != sys.base_prefix:
        return "other"
    return "system"


def _libc_string_cached() -> str:
    """``"glibc 2.39"`` / ``"musl 1.2.5"`` / ``"unknown"`` (best effort)."""
    try:
        lib, ver = platform.libc_ver()
        if lib:
            return f"{lib} {ver}".rstrip()
    except Exception:  # pragma: no cover - platform-specific
        pass
    out = _run_quiet(["ldd", "--version"], timeout=5.0)
    if out:
        m = re.search(r"(?i)musl[^0-9]*(\d+(?:\.\d+){1,2})", out)
        if m:
            return f"musl {m.group(1)}"
    return "unknown"


_libc_cache: list[str] = []


def _libc_string() -> str:
    """Memoised :func:`_libc_string_cached`."""
    if not _libc_cache:
        _libc_cache.append(_libc_string_cached())
    return _libc_cache[0]


def _platform_tag() -> str:
    """Best-effort wheel platform tag for the running interpreter."""
    machine = (platform.machine() or "unknown").lower()
    try:
        if sys.platform == "darwin":
            mac_ver = platform.mac_ver()[0] or "0.0"
            return f"macosx_{mac_ver.replace('.', '_')}_{machine}"
        libc = _libc_string()
        if libc.startswith("glibc"):
            ver = libc.split()[1] if " " in libc else ""
            if re.fullmatch(r"\d+\.\d+", ver):
                return f"manylinux_{ver.replace('.', '_')}_{machine}"
        if libc.startswith("musl"):
            ver = libc.split()[1] if " " in libc else ""
            if re.fullmatch(r"\d+\.\d+(?:\.\d+)?", ver):
                return f"musllinux_{ver.replace('.', '_')}_{machine}"
        return sysconfig.get_platform().lower().replace("-", "_").replace(".", "_")
    except Exception:  # pragma: no cover - never let capture crash
        return "unknown"


def _python_info() -> PythonInfo:
    """Describe the *running* interpreter."""
    return PythonInfo(
        version=platform.python_version(),
        implementation=platform.python_implementation().lower(),
        abiflags=_abiflags(),
        executable_kind=_executable_kind(),
        platform_tag=_platform_tag(),
    )


def _python_info_for(venv_dir: Path | None) -> PythonInfo:
    """Python info for the running interpreter, or for an unactivated venv.

    When ``venv_dir`` is given, a tiny probe is executed with that venv's
    interpreter (the venv is *never* activated).
    """
    if venv_dir is None:
        return _python_info()
    py = _venv_bin(venv_dir, "python")
    kind = "venv" if (venv_dir / "pyvenv.cfg").exists() else "unknown"
    if not py.exists():
        return replace(_python_info(), executable_kind=kind)
    out = _run_quiet([str(py), "-c", _PY_PROBE], timeout=30.0)
    if out:
        try:
            data = json.loads(out.strip().splitlines()[-1])
            return PythonInfo(
                version=str(data["version"]),
                implementation=str(data["implementation"]),
                abiflags=str(data.get("abiflags", "")),
                executable_kind=kind,
                platform_tag=_platform_tag(),
            )
        except (json.JSONDecodeError, KeyError, IndexError):
            pass
    return replace(_python_info(), executable_kind="unknown")


def _distro() -> str:
    """Human-readable distro string from ``/etc/os-release`` (best effort)."""
    try:
        text = Path("/etc/os-release").read_text(encoding="utf-8")
    except OSError:
        text = ""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line:
            key, _, value = line.partition("=")
            fields[key.strip()] = value.strip().strip('"')
    name = fields.get("NAME", "")
    version = fields.get("VERSION_ID", "")
    if name:
        return f"{name} {version}".strip()
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]}".strip()
    if sys.platform == "win32":
        return f"windows {platform.version()}".strip()
    return "unknown"


def _locale_string() -> str:
    """Preferred locale name without mutating process locale state."""
    for var in ("LC_ALL", "LC_CTYPE", "LANG"):
        value = os.environ.get(var)
        if value:
            return value
    try:
        name = locale.getlocale()[0]
        if name:
            return str(name)
    except Exception:  # pragma: no cover - exotic locales
        pass
    return ""


def _fs_case_sensitive() -> bool:
    """Probe whether the temp filesystem is case-sensitive."""
    import tempfile

    try:
        with tempfile.TemporaryDirectory(prefix="env-stamp-case-") as td:
            probe = Path(td) / "EnVsTaMpPrObE"
            probe.touch()
            return not (Path(td) / "envstampprobe").exists()
    except OSError:  # pragma: no cover - fall back to platform default
        return sys.platform != "darwin" and os.name != "nt"


def _current_umask() -> str:
    """Read the process umask (``"0o022"``) and restore it."""
    current = os.umask(0o022)
    os.umask(current)
    return f"0o{current:03o}"


def _os_info() -> OSInfo:
    name = {"win32": "windows", "darwin": "macos"}.get(sys.platform, sys.platform)
    return OSInfo(
        name=name,
        distro=_distro(),
        kernel=platform.release() or "unknown",
        libc=_libc_string(),
        locale=_locale_string(),
        fs_case_sensitive=_fs_case_sensitive(),
        umask=_current_umask(),
    )


def _venv_bin(venv_dir: Path, name: str = "python") -> Path:
    """Path of ``name`` inside a venv (POSIX ``bin/`` or Windows ``Scripts/``)."""
    suffix = ".exe" if os.name == "nt" else ""
    for sub in ("bin", "Scripts"):
        cand = venv_dir / sub / f"{name}{suffix}"
        if cand.exists():
            return cand
    return venv_dir / "bin" / f"{name}{suffix}"


def _site_packages(venv_dir: Path) -> list[Path]:
    """Locate site-packages directories under ``venv_dir`` (no activation)."""
    if venv_dir.name == "site-packages" and venv_dir.is_dir():
        return [venv_dir]
    found: list[Path] = []
    for pattern in ("lib/python*/site-packages", "Lib/site-packages"):
        found.extend(sorted(p for p in _scandir_glob(venv_dir, pattern) if p.is_dir()))
    return found


def _iter_dists(venv_dir: Path | None) -> Iterator[Distribution]:
    """Yield distributions from the running env, or from an arbitrary venv.

    Uses ``importlib.metadata.distributions(path=[...])`` so the target venv
    is inspected on disk without ever being activated.
    """
    if venv_dir is None:
        yield from distributions()
        return
    sp = _site_packages(venv_dir)
    if not sp:
        msg = f"no site-packages directory found under {venv_dir}"
        raise ValueError(msg)
    yield from distributions(path=[str(p) for p in sp])


def _wheel_tag(dist: Distribution) -> str:
    """Comma-joined ``Tag:`` lines from the dist-info ``WHEEL`` file."""
    wheel_meta = dist.read_text("WHEEL")
    if not wheel_meta:
        return ""
    tags = [line.split(":", 1)[1].strip() for line in wheel_meta.splitlines() if line.lower().startswith("tag:")]
    return ",".join(tags)


def _origin(dist: Distribution) -> str:
    """``"editable:<url>"`` / ``"direct:<url>"`` from ``direct_url.json``."""
    raw = dist.read_text("direct_url.json")
    if not raw:
        return ""
    try:
        info = json.loads(raw)
    except json.JSONDecodeError:
        return ""
    url = mask_url_credentials(str(info.get("url", "")))
    if not url:
        return ""
    editable = bool((info.get("dir_info") or {}).get("editable"))
    return f"{'editable' if editable else 'direct'}:{url}"


def _req_name(requirement: str) -> str:
    """Extract the canonicalised distribution name from a ``Requires-Dist``."""
    m = _REQ_NAME_RE.match(requirement)
    return canonicalize_name(m.group(1)) if m else ""


def _is_extra_only(requirement: str) -> bool:
    """True for ``Requires-Dist: foo ; extra == "bar"`` style requirements."""
    _, _, marker = requirement.partition(";")
    return bool(marker) and re.search(r"(?i)\bextra\b", marker) is not None


def _package_infos(dists: Iterable[Distribution], *, no_paths: bool) -> list[PackageInfo]:
    """Convert distributions into sorted :class:`PackageInfo` records.

    ``direct`` is computed locally: a package is *direct* when nothing else
    installed requires it (extra-only requirements are ignored).
    """
    dist_list = list(dists)
    required: set[str] = set()
    for dist in dist_list:
        for req in dist.requires or []:
            if _is_extra_only(req):
                continue
            name = _req_name(req)
            if name:
                required.add(name)
    infos: list[PackageInfo] = []
    for dist in dist_list:
        name = canonicalize_name(dist.metadata["Name"] or "")
        if not name:
            continue
        infos.append(
            PackageInfo(
                name=name,
                version=dist.version,
                direct=name not in required,
                installer=(dist.read_text("INSTALLER") or "").strip(),
                wheel_tag=_wheel_tag(dist),
                origin="" if no_paths else _origin(dist),
            )
        )
    return sorted(infos, key=lambda p: p.name)


def _tool_versions(venv_dir: Path | None = None) -> dict[str, str]:
    """Best-effort versions of :data:`TOOL_PROBES` found on PATH.

    When ``venv_dir`` is given, its own ``pip`` (if any) wins over the
    PATH one, so the stamp reflects the venv's toolchain.
    """
    probes: list[tuple[str, str]] = []
    if venv_dir is not None:
        venv_pip = _venv_bin(venv_dir, "pip")
        if venv_pip.exists():
            probes.append(("pip", str(venv_pip)))
    for name in TOOL_PROBES:
        if name == "pip" and any(n == "pip" for n, _ in probes):
            continue
        exe = shutil.which(name)
        if exe:
            probes.append((name, exe))
    tools: dict[str, str] = {}
    for name, exe in probes:
        out = _run_quiet([exe, "--version"], timeout=10.0)
        if not out:
            continue
        m = re.search(r"\d+(?:\.\d+)+", out)
        if m:
            tools[name] = m.group(0)
    return tools


def capture(
    *,
    venv: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
    allow_values: Iterable[str] = SAFE_VALUE_KEYS,
    no_redact: bool = False,
    no_paths: bool = False,
    with_tools: bool = True,
) -> Stamp:
    """Snapshot an environment into a redacted :class:`Stamp`.

    Args:
        venv: optional path to a virtual environment whose *packages* should
            be fingerprinted instead of the running environment's.  It is
            inspected via ``importlib.metadata.distributions(path=[...])``
            and a tiny version probe -- never activated.
        environ: env mapping to fingerprint (defaults to ``os.environ``);
            injectable for testing.
        allow_values: env-var names whose values may be recorded once they
            pass the deny-list/entropy checks (default TZ/LANG/PYTHONHASHSEED).
        no_redact: record every env value verbatim (see :func:`redact_env`).
        no_paths: strip editable/``file://`` package origins (leak safety).
        with_tools: probe external tool versions (pip/uv/gcc/clang/git).

    Returns:
        The stamp; serialise with :meth:`Stamp.to_json`.

    Raises:
        ValueError: if ``venv`` is given but has no site-packages directory.
    """
    venv_dir = Path(venv).expanduser() if venv is not None else None
    env_source = dict(os.environ if environ is None else environ)
    names, safe = redact_env(env_source, allow_values=allow_values, no_redact=no_redact)
    packages = _package_infos(_iter_dists(venv_dir), no_paths=no_paths)
    return Stamp.build(
        python=_python_info_for(venv_dir),
        os=_os_info(),
        packages=packages,
        env_keys=names,
        env_redacted=safe,
        tools=_tool_versions(venv_dir) if with_tools else {},
    )


@dataclass(frozen=True)
class Change:
    """One ranked difference between two stamps.

    Attributes:
        axis: ``"interpreter"``, ``"os"``, ``"packages"``, ``"env"`` or
            ``"tools"``.
        rank: 1 (most likely relevant) .. 5 (env-var names only).
        kind: ``"changed"``, ``"added"``, ``"removed"``, ``"major"``,
            ``"minor"``, ``"patch"``, ``"wheel-tag"``, ``"value"`` or
            ``"names"``.
        name: machine-readable key (package name, ``"python"``, ``"libc"``,
            ``"env:+"`` ...).
        detail: one-line human description, safe to paste into an issue.
        severity: secondary sort key inside a rank (higher sorts first).
    """

    axis: str
    rank: int
    kind: str
    name: str
    detail: str
    severity: int = 0


def _name_list(names: Sequence[str], what: str) -> str:
    shown = ", ".join(names[:8])
    more = f" (+{len(names) - 8} more)" if len(names) > 8 else ""
    return f"{len(names)} env-var name(s) {what}: {shown}{more}  [names only, values never recorded]"


def diff_stamps(a: Stamp, b: Stamp) -> list[Change]:
    """Rank the differences between baseline ``a`` and suspect ``b``.

    Ordering (rank, then -severity, then name):

    1. Interpreter version/implementation/abiflags/platform tag and libc.
    2. Packages added/removed (binary/C-extension first) and wheel-tag
       mismatches at equal versions.
    3. Package version changes (major first), distro and kernel changes.
    4. Locale, ``LANG``/``TZ``/``PYTHONHASHSEED`` safe values, filesystem
       case-sensitivity, umask, tool versions.
    5. Env-var *names* present in only one stamp (values are never
       recorded, hence never diffed).

    Returns:
        Sorted list of :class:`Change`; render with
        :func:`render_terminal` / :func:`render_markdown` / :func:`render_json`.
    """
    changes: list[Change] = []
    pa, pb = a.python, b.python
    if pa.version != pb.version:
        scope = _version_change_scope(pa.version, pb.version)
        severity = {"major": 30, "minor": 20}.get(scope, 10)
        changes.append(
            Change(
                "interpreter",
                1,
                scope if scope in ("major", "minor", "patch") else "changed",
                "python",
                f"python {pa.version} -> {pb.version} ({scope})",
                severity,
            )
        )
    if pa.implementation != pb.implementation:
        changes.append(
            Change(
                "interpreter",
                1,
                "changed",
                "implementation",
                f"implementation {pa.implementation} -> {pb.implementation}",
                25,
            )
        )
    if pa.abiflags != pb.abiflags:
        changes.append(
            Change("interpreter", 1, "changed", "abiflags", f"abiflags {pa.abiflags!r} -> {pb.abiflags!r}", 5)
        )
    if pa.platform_tag != pb.platform_tag:
        changes.append(
            Change(
                "interpreter", 1, "changed", "platform_tag", f"platform tag {pa.platform_tag} -> {pb.platform_tag}", 8
            )
        )
    if a.os.libc != b.os.libc and "unknown" not in (a.os.libc, b.os.libc):
        changes.append(Change("os", 1, "changed", "libc", f"libc {a.os.libc} -> {b.os.libc}", 15))
    ma = {p.name: p for p in a.packages}
    mb = {p.name: p for p in b.packages}
    for name in sorted(ma.keys() - mb.keys()):
        pkg = ma[name]
        binary = name in BINARY_PACKAGES
        changes.append(
            Change(
                "packages",
                2,
                "removed",
                name,
                f"{name} {pkg.version} present only in baseline{' (binary/C-extension)' if binary else ''}",
                10 if binary else 0,
            )
        )
    for name in sorted(mb.keys() - ma.keys()):
        pkg = mb[name]
        binary = name in BINARY_PACKAGES
        changes.append(
            Change(
                "packages",
                2,
                "added",
                name,
                f"{name} {pkg.version} present only in suspect{' (binary/C-extension)' if binary else ''}",
                10 if binary else 0,
            )
        )
    for name in sorted(ma.keys() & mb.keys()):
        x, y = ma[name], mb[name]
        if x.version != y.version:
            scope = _version_change_scope(x.version, y.version)
            severity = {"major": 3, "minor": 2}.get(scope, 1)
            changes.append(
                Change(
                    "packages",
                    3,
                    scope if scope in ("major", "minor") else "changed",
                    name,
                    f"{name} {x.version} -> {y.version} ({scope})",
                    severity,
                )
            )
        elif x.wheel_tag != y.wheel_tag and (x.wheel_tag or y.wheel_tag):
            changes.append(
                Change(
                    "packages",
                    2,
                    "wheel-tag",
                    name,
                    f"{name} {y.version}: same version, different wheel "
                    f"({x.wheel_tag or 'n/a'} vs {y.wheel_tag or 'n/a'})",
                    5,
                )
            )
    if a.os.distro != b.os.distro and "unknown" not in (a.os.distro, b.os.distro):
        changes.append(Change("os", 3, "changed", "distro", f"distro {a.os.distro} -> {b.os.distro}", 2))
    if a.os.kernel != b.os.kernel:
        changes.append(Change("os", 3, "changed", "kernel", f"kernel {a.os.kernel} -> {b.os.kernel}", 1))
    if a.os.locale != b.os.locale:
        changes.append(
            Change("os", 4, "changed", "locale", f"locale {a.os.locale or 'n/a'} -> {b.os.locale or 'n/a'}", 3)
        )
    if a.os.fs_case_sensitive != b.os.fs_case_sensitive:
        changes.append(
            Change(
                "os",
                4,
                "changed",
                "fs_case_sensitive",
                "filesystem case-sensitivity: "
                f"{'sensitive' if a.os.fs_case_sensitive else 'insensitive'} -> "
                f"{'sensitive' if b.os.fs_case_sensitive else 'insensitive'}",
                4,
            )
        )
    if a.os.umask != b.os.umask:
        changes.append(Change("os", 4, "changed", "umask", f"umask {a.os.umask} -> {b.os.umask}", 3))
    for key in sorted(a.env_redacted.keys() & b.env_redacted.keys()):
        if a.env_redacted[key] != b.env_redacted[key]:
            changes.append(Change("env", 4, "value", key, f"{key}: {a.env_redacted[key]} -> {b.env_redacted[key]}", 2))
    for tool in sorted(a.tools.keys() | b.tools.keys()):
        va, vb = a.tools.get(tool), b.tools.get(tool)
        if va != vb:
            kind = "changed" if (va and vb) else ("removed" if va else "added")
            changes.append(Change("tools", 4, kind, tool, f"tool {tool}: {va or 'absent'} -> {vb or 'absent'}", 1))
    env_added = sorted(set(b.env_keys) - set(a.env_keys))
    env_removed = sorted(set(a.env_keys) - set(b.env_keys))
    if env_added:
        changes.append(Change("env", 5, "names", "env:+", _name_list(env_added, "present only in suspect"), 0))
    if env_removed:
        changes.append(Change("env", 5, "names", "env:-", _name_list(env_removed, "present only in baseline"), 0))
    changes.sort(key=lambda c: (c.rank, -c.severity, c.name, c.detail))
    return changes


def render_terminal(
    changes: Sequence[Change], *, max_lines: int | None = DEFAULT_MAX_DIFF_LINES, header: str | None = None
) -> str:
    """Render ranked changes as plain terminal text (default: top 10 lines)."""
    lines: list[str] = []
    if header:
        lines.extend([header, ""])
    if not changes:
        lines.append("No differences: the two stamps describe equivalent environments.")
        return "\n".join(lines)
    shown = list(changes) if max_lines is None else list(changes[:max_lines])
    for c in shown:
        lines.append(f"[{c.rank}] {c.axis:<12} {c.name:<20} {c.detail}")
    hidden = len(changes) - len(shown)
    if hidden > 0:
        lines.append(f"... and {hidden} more (ranked lower; use --all to show)")
    return "\n".join(lines)


def render_markdown(changes: Sequence[Change], *, max_lines: int | None = DEFAULT_MAX_DIFF_LINES) -> str:
    """Render ranked changes as a Markdown bullet list for pasting into issues."""
    if not changes:
        return "_No differences between the two environment stamps._"
    shown = list(changes) if max_lines is None else list(changes[:max_lines])
    out = [f"**{len(changes)} environment difference(s)** (rank 1 = most likely relevant):", ""]
    for c in shown:
        out.append(f"- `[{c.rank}]` **{c.axis}** {c.name} -- {c.detail}")
    hidden = len(changes) - len(shown)
    if hidden > 0:
        out.append(f"- _... {hidden} more (lower relevance)_")
    return "\n".join(out)


def render_json(changes: Sequence[Change]) -> str:
    """Render changes as a JSON array of plain dicts."""
    return json.dumps([asdict(c) for c in changes], indent=2, ensure_ascii=True)


@dataclass(frozen=True, order=True)
class Pin:
    """A reproducible package pin: canonical name + exact version."""

    name: str
    version: str

    def spec(self) -> str:
        """pip requirement string (``name==version``)."""
        return f"{self.name}=={self.version}"


@dataclass(frozen=True)
class EnvProfile:
    """How to build the child env for a candidate test run.

    ``mode="current"`` runs with the live environment (plus venv PATH).
    Any other mode starts from the *baseline* env surface (names recorded in
    the baseline stamp + infra keys + baseline safe values), then applies
    ``unset``/``overrides`` transitions that move it toward the suspect env.
    """

    mode: str = "baseline"
    unset: frozenset[str] = frozenset()
    overrides: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Candidate:
    """A fully specified environment to run the test in."""

    packages: frozenset[Pin]
    interpreter: str
    env: EnvProfile = EnvProfile("baseline")
    channel: str = "main"
    """Venv placement key: parallel axis probes get distinct channels."""


@dataclass(frozen=True)
class _Atomic:
    """One atomic baseline->suspect transition for delta-debugging."""

    axis: str
    kind: str
    name: str
    payload: str = ""


class _BudgetExhausted(RuntimeError):
    """Raised when ``--max-runs`` test executions have been spent."""

    def __init__(self, message: str, partial: list[_Atomic] | None = None) -> None:
        "Initialize the instance state from the supplied arguments."
        super().__init__(message)
        self.partial = partial


def _pins_from_stamp(stamp: Stamp, notes: list[str]) -> frozenset[Pin]:
    """Extract installable pins from a stamp.

    Editable/``file://`` origins are not reproducible from a stamp; they are
    noted and pinned by ``name==version`` instead.
    """
    pins: set[Pin] = set()
    for pkg in stamp.packages:
        if pkg.origin:
            notes.append(
                f"{pkg.name}: installed from {pkg.origin}; bisect pins it as "
                f"{pkg.name}=={pkg.version} instead (origin not reproducible)"
            )
        pins.add(Pin(pkg.name, pkg.version))
    return frozenset(pins)


def _package_items(base_pins: frozenset[Pin], susp_pins: frozenset[Pin]) -> list[_Atomic]:
    """Atomic package transitions (baseline -> suspect)."""
    bm = {p.name: p for p in base_pins}
    sm = {p.name: p for p in susp_pins}
    items: list[_Atomic] = []
    for name in sorted(sm.keys() - bm.keys()):
        items.append(_Atomic("packages", "add-pkg", name, sm[name].version))
    for name in sorted(bm.keys() - sm.keys()):
        items.append(_Atomic("packages", "remove-pkg", name, bm[name].version))
    for name in sorted(bm.keys() & sm.keys()):
        if bm[name].version != sm[name].version:
            items.append(_Atomic("packages", "change-pkg", name, sm[name].version))
    return items


def _env_items(baseline: Stamp, suspect: Stamp) -> tuple[list[_Atomic], list[str]]:
    """Atomic env-var transitions (baseline -> suspect).

    Returns ``(items, blind_spots)``: keys that exist only on the suspect
    side but whose values were never captured (redacted) cannot be replayed;
    they are reported as blind spots instead of silently ignored.
    """
    items: list[_Atomic] = []
    blind: list[str] = []
    base_keys, susp_keys = set(baseline.env_keys), set(suspect.env_keys)
    for key in sorted(susp_keys - base_keys):
        if key in suspect.env_redacted:
            items.append(_Atomic("env", "set-env", key, suspect.env_redacted[key]))
        else:
            blind.append(key)
    for key in sorted(base_keys - susp_keys):
        if key in os.environ:
            items.append(_Atomic("env", "unset-env", key))
    for key in sorted(baseline.env_redacted.keys() & suspect.env_redacted.keys()):
        if baseline.env_redacted[key] != suspect.env_redacted[key]:
            items.append(_Atomic("env", "set-env", key, suspect.env_redacted[key]))
    return items, blind


def _apply_package_items(base_pins: frozenset[Pin], items: Sequence[_Atomic]) -> frozenset[Pin]:
    """Baseline pins with the given package transitions applied."""
    pins = {p.name: p for p in base_pins}
    for item in items:
        if item.kind == "remove-pkg":
            pins.pop(item.name, None)
        else:
            pins[item.name] = Pin(item.name, item.payload)
    return frozenset(pins.values())


def _apply_env_items(base_profile: EnvProfile, items: Sequence[_Atomic]) -> EnvProfile:
    """Baseline env profile with the given env transitions applied."""
    if not items:
        return base_profile
    unset = set(base_profile.unset)
    overrides = dict(base_profile.overrides)
    for item in items:
        if item.kind == "unset-env":
            unset.add(item.name)
            overrides.pop(item.name, None)
        else:
            overrides[item.name] = item.payload
            unset.discard(item.name)
    return EnvProfile("derived", frozenset(unset), tuple(sorted(overrides.items())))


def _locate_interpreter(want_version: str) -> str | None:
    """Find an interpreter matching ``want_version`` (exact, then X.Y)."""
    if want_version == platform.python_version():
        return sys.executable
    mm = ".".join(str(part) for part in _version_tuple(want_version)[:2])
    if not mm:
        return None
    for name in (f"python{mm}", f"python{mm.replace('.', '')}"):
        exe = shutil.which(name)
        if exe:
            return exe
    return None


def _refusal_reasons(baseline: Stamp, suspect: Stamp) -> list[str]:
    """System-level differences env-stamp cannot and will not bisect across."""
    reasons: list[str] = []
    if baseline.python.implementation != suspect.python.implementation:
        reasons.append(
            f"interpreter implementation differs ({baseline.python.implementation} vs {suspect.python.implementation})"
        )
    if _version_tuple(baseline.python.version)[:2] != _version_tuple(suspect.python.version)[:2]:
        reasons.append(
            f"interpreter major.minor differs "
            f"({baseline.python.version} vs {suspect.python.version}); "
            "only patch-level differences can be bisected"
        )
    if baseline.os.libc != suspect.os.libc and "unknown" not in (baseline.os.libc, suspect.os.libc):
        reasons.append(
            f"C library differs ({baseline.os.libc} vs {suspect.os.libc}) -- system-level, outside env-stamp's control"
        )
    if baseline.os.name != suspect.os.name:
        reasons.append(f"operating system differs ({baseline.os.name} vs {suspect.os.name})")
    return reasons


def _changes_from_items(items: Sequence[_Atomic]) -> list[Change]:
    """Render atomic transitions as :class:`Change` records for the report."""
    out: list[Change] = []
    for item in items:
        if item.axis == "packages":
            if item.kind == "add-pkg":
                rank, kind, detail = (2, "added", f"{item.name} {item.payload} present only in suspect")
            elif item.kind == "remove-pkg":
                rank, kind, detail = (2, "removed", f"{item.name} {item.payload} present only in baseline")
            else:
                rank, kind, detail = 3, "changed", f"{item.name} -> {item.payload}"
        elif item.kind == "set-env":
            rank, kind, detail = (4, "value", f"{item.name}={item.payload} (safe value from suspect)")
        else:
            rank, kind, detail = (5, "names", f"unsetting {item.name} (absent in suspect)")
        out.append(Change(item.axis, rank, kind, item.name, detail))
    return sorted(out, key=lambda c: (c.rank, c.name))


@dataclass(frozen=True)
class BisectReport:
    """Outcome of a :meth:`Bisector.run` invocation."""

    outcome: str
    """``found`` | ``interaction`` | ``not-found`` | ``refused`` |
    ``baseline-fails`` | ``budget-exhausted`` | ``error``."""
    culprits: list[Change]
    """Minimal change set that flips the test from pass to fail."""
    runs_used: int
    cache_hits: int
    max_runs: int
    notes: list[str]
    failing_output: str = ""
    _EXIT_CODES: ClassVar[dict[str, int]] = {
        "found": 0,
        "interaction": 0,
        "not-found": 1,
        "refused": 2,
        "baseline-fails": 3,
        "budget-exhausted": 4,
        "error": 5,
    }

    @property
    def exit_code(self) -> int:
        """Process exit code for this outcome (see module docstring)."""
        return self._EXIT_CODES.get(self.outcome, 5)

    def render(self, *, verbose: bool = False) -> str:
        """Human-readable multi-line report."""
        titles = {
            "found": "CULPRIT FOUND",
            "interaction": "INTERACTION FOUND",
            "not-found": "NO CULPRIT ISOLATED",
            "refused": "REFUSED (system-level difference)",
            "baseline-fails": "BASELINE FAILS",
            "budget-exhausted": "RUN BUDGET EXHAUSTED",
            "error": "ERROR",
        }
        lines = [f"env-stamp bisect: {titles.get(self.outcome, self.outcome.upper())}"]
        if self.outcome == "refused":
            lines.append("  env-stamp refuses to bisect across system-level differences:")
            lines.extend(f"  - {note}" for note in self.notes)
            lines.append(
                "  hint: compare the stamps with `env-stamp diff` instead; "
                "rebuilding OS images / system libraries is out of scope."
            )
        else:
            for c in self.culprits:
                lines.append(f"  culprit [{c.rank}] {c.axis}: {c.detail}")
            if not self.culprits and self.outcome in {"not-found", "budget-exhausted"}:
                lines.append("  no minimal change set could be isolated")
        lines.append(f"  test runs: {self.runs_used}/{self.max_runs}   cache hits: {self.cache_hits}")
        for note in self.notes:
            lines.append(f"  note: {note}")
        if verbose and self.failing_output:
            lines.append("  last failing test output (tail):")
            lines.extend(f"    | {line}" for line in self.failing_output.splitlines()[-12:])
        return "\n".join(lines)


class Bisector:
    """Rebuild candidate environments and find what flips a test to FAIL.

    The bisector compares a *baseline* stamp (known-good machine) with a
    *suspect* stamp (the failing environment, usually captured locally),
    then probes one axis at a time -- packages, interpreter patch version,
    env vars -- and delta-debugs the guilty axis to the minimal change set.

    Example:
        >>> bisector = Bisector(test_cmd="pytest -x tests/test_x.py", baseline=good, suspect=bad)
        >>> report = bisector.run()
        >>> report.outcome, report.exit_code
        ('found', 0)

    Notes:
        * ``run()`` may be called exactly once per instance.
        * Test outcomes are cached by candidate hash, so repeated candidates
          are free; ``runs_used`` counts actual subprocess executions.
        * ``--parallel`` parallelises only the axis-level probes (one venv
          each); within-axis minimisation is always sequential on the shared
          venv for that axis.
    """

    def __init__(
        self,
        *,
        test_cmd: str,
        baseline: Stamp,
        suspect: Stamp,
        python_bin: str | None = None,
        find_links: Sequence[str | os.PathLike[str]] = (),
        max_runs: int = DEFAULT_MAX_RUNS,
        timeout: float = DEFAULT_TEST_TIMEOUT,
        workdir: str | os.PathLike[str] | None = None,
        keep: bool = False,
        prefer_uv: bool = True,
        parallel: bool = False,
        quiet: bool = False,
    ) -> None:
        """
        Args:
            test_cmd: shell command run in each candidate environment; exit
                code 0 means PASS, anything else (or timeout) means FAIL.
            baseline: stamp of the environment where the test passes.
            suspect: stamp of the environment where it fails.
            python_bin: interpreter used to build throwaway venvs (default:
                the interpreter running env-stamp).
            find_links: directories of local wheels; when given, installs go
                ``--no-index --find-links`` so everything works offline.
            max_runs: hard cap on test executions (cache hits are free).
            timeout: per-test timeout in seconds.
            workdir: where throwaway venvs live (default: a fresh temp dir).
            keep: keep the venvs after the run for inspection.
            prefer_uv: use ``uv pip`` when available (falls back to pip).
            parallel: run the axis-level probes concurrently.
            quiet: suppress progress logging to stderr.
        """
        import tempfile

        if not test_cmd.strip():
            msg = "test_cmd must be a non-empty shell command"
            raise ValueError(msg)
        if max_runs < 2:
            msg = "max_runs must be >= 2 (baseline verify + at least one probe)"
            raise ValueError(msg)
        self.test_cmd = test_cmd
        self.baseline = baseline
        self.suspect = suspect
        self.python_bin = python_bin or sys.executable
        self.find_links = tuple(Path(p).expanduser() for p in find_links)
        self.max_runs = max_runs
        self.timeout = timeout
        self.keep = keep
        self.parallel = parallel
        self.quiet = quiet
        if workdir is None:
            self.workdir = Path(tempfile.mkdtemp(prefix="env-stamp-bisect-"))
        else:
            self.workdir = Path(workdir).expanduser()
        self.workdir.mkdir(parents=True, exist_ok=True)
        self._use_uv = prefer_uv and shutil.which("uv") is not None
        self._runs = 0
        self._cache_hits = 0
        self._cache: dict[str, bool] = {}
        self._venvs: dict[str, Path] = {}
        self._installed: dict[Path, frozenset[Pin]] = {}
        self._lock = threading.Lock()
        self._notes: list[str] = []
        self._last_fail_output = ""
        self._ran = False

    @property
    def runs_used(self) -> int:
        """Number of actual test executions so far (cache hits excluded)."""
        return self._runs

    @property
    def cache_hits(self) -> int:
        """Number of candidate lookups served from the result cache."""
        return self._cache_hits

    def run(self) -> BisectReport:
        """Execute the bisection and return a :class:`BisectReport`.

        Cleans up throwaway venvs afterwards unless ``keep=True``.
        """
        if self._ran:
            msg = "Bisector.run() may only be called once"
            raise RuntimeError(msg)
        self._ran = True
        try:
            return self._run_inner()
        finally:
            if not self.keep:
                for venv_dir in set(self._venvs.values()):
                    shutil.rmtree(venv_dir, ignore_errors=True)

    def _run_inner(self) -> BisectReport:

        from concurrent.futures import ThreadPoolExecutor

        def report(outcome: str, culprits: list[Change] | None = None) -> BisectReport:
            return BisectReport(
                outcome=outcome,
                culprits=culprits or [],
                runs_used=self._runs,
                cache_hits=self._cache_hits,
                max_runs=self.max_runs,
                notes=list(self._notes),
                failing_output=self._last_fail_output,
            )

        reasons = _refusal_reasons(self.baseline, self.suspect)
        if reasons:
            return BisectReport("refused", [], 0, 0, self.max_runs, reasons)
        base_pins = _pins_from_stamp(self.baseline, self._notes)
        susp_pins = _pins_from_stamp(self.suspect, self._notes)
        base_profile = EnvProfile("baseline")
        try:
            if not self._run_test(Candidate(base_pins, self.python_bin, base_profile)):
                self._notes.append(
                    "the test FAILS on the reconstructed baseline environment; "
                    "there is nothing to bisect (check the test and the baseline stamp)"
                )
                return report("baseline-fails")
        except _BudgetExhausted:
            return report("budget-exhausted")
        pkg_items = _package_items(base_pins, susp_pins)
        env_items, blind = _env_items(self.baseline, self.suspect)
        self._notes.extend(
            f"env var '{key}' exists only on the suspect side but its value was "
            "never captured (redacted) -- it is a bisect blind spot"
            for key in blind
        )

        def channel(axis: str) -> str:
            return f"axis-{axis}" if self.parallel else "main"

        probes: dict[str, Candidate] = {}
        if pkg_items:
            probes["packages"] = Candidate(susp_pins, self.python_bin, base_profile, channel("packages"))
        if self.suspect.env_keys != self.baseline.env_keys or self.suspect.env_redacted != self.baseline.env_redacted:
            probes["env"] = Candidate(base_pins, self.python_bin, EnvProfile("current"), channel("env"))
        if self.suspect.python.version != self.baseline.python.version:
            located = _locate_interpreter(self.suspect.python.version)
            if located is None:
                self._notes.append(
                    f"interpreter {self.baseline.python.version} -> "
                    f"{self.suspect.python.version}, but no matching interpreter "
                    "found on PATH; interpreter axis not testable"
                )
            else:
                probes["interpreter"] = Candidate(base_pins, located, base_profile, channel("interpreter"))
        culprits: list[Change] = []
        try:
            if probes and self.parallel and len(probes) > 1:
                with ThreadPoolExecutor(max_workers=len(probes)) as pool:
                    future_axis = {pool.submit(self._run_test, cand): ax for ax, cand in probes.items()}
                    results = {ax: fut.result() for fut, ax in future_axis.items()}
            else:
                results = {ax: self._run_test(cand) for ax, cand in probes.items()}
            failing_axes = [ax for ax, ok in results.items() if not ok]
            if failing_axes:
                for ax in failing_axes:
                    if ax == "interpreter":
                        culprits.append(
                            Change(
                                "interpreter",
                                1,
                                "changed",
                                "python",
                                f"switching the interpreter alone "
                                f"({self.baseline.python.version} -> {self.suspect.python.version}) "
                                "flips the test to FAIL",
                                10,
                            )
                        )
                        continue
                    items = pkg_items if ax == "packages" else env_items
                    minimal = self._ddmin(items, base_pins, base_profile)
                    if not minimal:
                        self._notes.append(
                            f"{ax} axis flips the test only in the live environment; "
                            "the exact change could not be reconstructed (uncaptured "
                            "values are blind spots)"
                        )
                        culprits.append(Change(ax, 5, "names", ax, f"{ax} axis difference flips the test"))
                    else:
                        culprits.extend(_changes_from_items(minimal))
                if len(failing_axes) > 1:
                    self._notes.append("multiple axes independently flip the test: " + ", ".join(sorted(failing_axes)))
                return report("found", culprits)
            full = Candidate(susp_pins, self.python_bin, EnvProfile("current"))
            if not self._run_test(full):
                minimal = self._ddmin(pkg_items + env_items, base_pins, base_profile)
                if minimal:
                    culprits = _changes_from_items(minimal)
                    self._notes.append(
                        "no single axis reproduces the failure; the minimal set below combines axes (interaction)"
                    )
                    return report("interaction", culprits)
                self._notes.append(
                    "the failure depends on env values that were never captured; it cannot be minimised, only observed"
                )
                return report("interaction")
            self._notes.append(
                "the test passes in every reconstructed candidate; the failure "
                "likely depends on untracked state (cwd, files on disk, system "
                "libraries, randomness) or is flaky"
            )
            return report("not-found")
        except _BudgetExhausted as exc:
            partial = exc.partial or []
            if partial:
                culprits = _changes_from_items(partial)
                self._notes.append(
                    "run budget exhausted mid-minimisation; the culprit set shown "
                    "is the best-known failing set and may not be minimal"
                )
                return report("budget-exhausted", culprits)
            self._notes.append(str(exc))
            return report("budget-exhausted")

    def _run_test(self, cand: Candidate) -> bool:
        """Run the test in a candidate environment; True means PASS.

        Results are cached by candidate hash; timeouts count as FAIL.
        """
        import subprocess

        key = self._cache_key(cand)
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache_hits += 1
                self._log(f"[cache hit #{self._cache_hits}] pins={len(cand.packages)} env={cand.env.mode}")
                return cached
        if self._runs >= self.max_runs:
            msg = f"run budget of {self.max_runs} test executions exhausted before a verdict"
            raise _BudgetExhausted(msg)
        venv_dir = self._venv_for(cand.interpreter, cand.channel)
        self._sync(venv_dir, cand.packages)
        env = self._child_env(cand.env, venv_dir)
        started = time.monotonic()
        try:
            proc = subprocess.run(
                self.test_cmd, shell=True, env=env, capture_output=True, text=True, timeout=self.timeout, check=False
            )
            passed = proc.returncode == 0
            output = (proc.stdout or "") + (proc.stderr or "")
        except subprocess.TimeoutExpired:
            passed = False
            output = f"<test timed out after {self.timeout:g}s>"
            self._notes.append("at least one candidate run timed out (counted as FAIL)")
        elapsed = time.monotonic() - started
        with self._lock:
            self._runs += 1
            self._cache[key] = passed
        if not passed:
            self._last_fail_output = output[-2000:]
        self._log(
            f"[run {self._runs}/{self.max_runs}] channel={cand.channel} "
            f"pins={len(cand.packages)} env={cand.env.mode} -> "
            f"{'PASS' if passed else 'FAIL'} ({elapsed:.1f}s)"
        )
        return passed

    def _cache_key(self, cand: Candidate) -> str:
        """Hash of the candidate delta set + test command (channel-free)."""
        payload = json.dumps(
            {
                "test": self.test_cmd,
                "interpreter": cand.interpreter,
                "packages": sorted(p.spec() for p in cand.packages),
                "env_mode": cand.env.mode,
                "env_unset": sorted(cand.env.unset),
                "env_set": [list(kv) for kv in cand.env.overrides],
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.blake2b(payload.encode("utf-8"), digest_size=16).hexdigest()

    def _venv_for(self, interpreter: str, channel: str) -> Path:
        """Create (once) and return the throwaway venv for a channel."""
        from venv import create as _venv_create

        key = f"{channel}:{interpreter}"
        with self._lock:
            existing = self._venvs.get(key)
        if existing is not None:
            return existing
        slug = hashlib.blake2b(key.encode("utf-8"), digest_size=6).hexdigest()
        safe_channel = re.sub(r"[^A-Za-z0-9_.-]", "-", channel)
        venv_dir = self.workdir / f"venv-{safe_channel}-{slug}"
        self._log(f"creating venv for channel '{channel}' with {interpreter}")
        _venv_create(venv_dir, with_pip=not self._use_uv)
        with self._lock:
            self._venvs[key] = venv_dir
            self._installed.setdefault(venv_dir, frozenset())
        return venv_dir

    def _sync(self, venv_dir: Path, pins: frozenset[Pin]) -> None:
        """Install/uninstall so the venv contains exactly ``pins``."""
        with self._lock:
            current = self._installed.get(venv_dir, frozenset())
        if current == pins:
            return
        to_remove = current - pins
        to_add = pins - current
        if to_remove:
            names = [p.name for p in sorted(to_remove)]
            if self._use_uv:
                self._installer(venv_dir, ["uninstall", *names])
            else:
                self._installer(venv_dir, ["uninstall", "-y", *names])
        if to_add:
            args = ["install", "--no-deps", *self._index_args()]
            args.extend(p.spec() for p in sorted(to_add))
            self._installer(venv_dir, args)
        with self._lock:
            self._installed[venv_dir] = pins

    def _index_args(self) -> list[str]:
        """Offline index arguments when ``find_links`` directories are given."""
        if not self.find_links:
            return []
        args = ["--no-index"]
        for directory in self.find_links:
            args.extend(["--find-links", str(directory)])
        return args

    def _installer(self, venv_dir: Path, args: Sequence[str]) -> None:
        """Run pip (or uv) against a throwaway venv; raise on failure."""
        import subprocess

        py = _venv_bin(venv_dir, "python")
        if self._use_uv:
            cmd = ["uv", "pip", *args, "--python", str(py)]
        else:
            cmd = [str(py), "-m", "pip", *args]
        self._log("$ " + " ".join(cmd))
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            msg = f"package manager failed to launch: {exc}"
            raise RuntimeError(msg) from None
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "")[-1500:]
            msg = f"package operation failed ({' '.join(args[:2])} ...):\n{tail}"
            raise RuntimeError(msg)

    def _child_env(self, profile: EnvProfile, venv_dir: Path) -> dict[str, str]:
        """Build the environment for a candidate test run.

        ``mode="current"`` inherits the live environment; otherwise the
        baseline env surface is reconstructed (names from the baseline
        stamp + infra keys + safe recorded values), then transitions are
        applied.  PYTHONPATH/PYTHONHOME are always dropped so they cannot
        inject packages into the candidate venv.
        """
        if profile.mode == "current":
            env = dict(os.environ)
        else:
            allowed = set(self.baseline.env_keys) | INFRA_ENV_KEYS
            env = {k: v for k, v in os.environ.items() if k in allowed}
            env.update(self.baseline.env_redacted)
        for key in profile.unset:
            env.pop(key, None)
        for key, value in profile.overrides:
            env[key] = value
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        env.pop("__PYVENV_LAUNCHER__", None)
        bin_dir = _venv_bin(venv_dir, "python").parent
        env["PATH"] = os.pathsep.join([str(bin_dir), env.get("PATH", "")])
        env["VIRTUAL_ENV"] = str(venv_dir)
        return env

    def _ddmin(self, items: list[_Atomic], base_pins: frozenset[Pin], base_profile: EnvProfile) -> list[_Atomic]:
        """Minimise a failure-inducing transition set (ddmin).

        Precondition: the caller verified that applying *all* items fails.
        Returns the minimal subset that still fails (possibly empty when the
        full set unexpectedly passes -- a blind-spot situation).
        """
        if not items:
            return []
        if self._run_subset(items, base_pins, base_profile):
            return []
        work = list(items)
        granularity = 2
        while len(work) >= 2:
            try:
                chunks = _partition(work, granularity)
                shrink = next((c for c in chunks if c and not self._run_subset(c, base_pins, base_profile)), None)
                if shrink is not None:
                    work = shrink
                    granularity = 2
                    continue
                drop: list[_Atomic] | None = None
                for chunk in chunks:
                    if not chunk or len(chunk) == len(work):
                        continue
                    complement = [i for i in work if i not in chunk]
                    if not self._run_subset(complement, base_pins, base_profile):
                        drop = chunk
                        break
                if drop is not None:
                    work = [i for i in work if i not in drop]
                    granularity = max(2, granularity - 1)
                    continue
                if granularity >= len(work):
                    break
                granularity = min(len(work), granularity * 2)
            except _BudgetExhausted:
                msg = "run budget exhausted during minimisation"
                raise _BudgetExhausted(msg, partial=work) from None
        return work

    def _run_subset(self, subset: Sequence[_Atomic], base_pins: frozenset[Pin], base_profile: EnvProfile) -> bool:
        """Apply ``subset`` to the baseline and run the test (True = PASS)."""
        pins = _apply_package_items(base_pins, [i for i in subset if i.axis == "packages"])
        profile = _apply_env_items(base_profile, [i for i in subset if i.axis == "env"])
        return self._run_test(Candidate(pins, self.python_bin, profile))

    def _log(self, message: str) -> None:
        if not self.quiet:
            print(message, file=sys.stderr)


def _parse_allow_values(spec: str) -> set[str]:
    """Parse a comma-separated ``--allow-values`` argument."""
    return {part.strip() for part in spec.split(",") if part.strip()}


def _load_stamp(source: str | os.PathLike[str] | None, *, stdin: bool = False) -> Stamp:
    """Load and hash-verify a stamp from a file path (or stdin)."""
    if stdin:
        data = json.load(sys.stdin)
    else:
        if source is None:
            msg = "missing stamp file argument"
            raise ValueError(msg)
        data = json.loads(Path(source).read_text(encoding="utf-8"))
    return Stamp.from_dict(data, verify=True)


def _cmd_capture(args: argparse.Namespace) -> int:
    """Handle ``env-stamp capture``."""
    if args.no_redact:
        print(
            "WARNING: --no-redact disables redaction: ALL environment variable "
            "VALUES will be recorded.\n"
            "         Do not share the resulting file.",
            file=sys.stderr,
        )
    stamp = capture(
        venv=args.venv,
        allow_values=_parse_allow_values(args.allow_values),
        no_redact=args.no_redact,
        no_paths=args.no_paths,
        with_tools=not args.no_tools,
    )
    text = stamp.to_json()
    if args.out is None:
        print(text)
    else:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(args.out, text + "\n", encoding="utf-8")
        if not args.quiet:
            print(
                f"wrote {args.out} ({len(stamp.packages)} packages, "
                f"{len(stamp.env_keys)} env names, {len(stamp.env_redacted)} safe "
                f"values, {stamp.hash[:26]}...)",
                file=sys.stderr,
            )
    return 0


def _cmd_diff(args: argparse.Namespace) -> int:
    """Handle ``env-stamp diff``."""
    baseline = _load_stamp(args.baseline)
    if args.stdin:
        if args.suspect:
            print("env-stamp: error: --stdin cannot be combined with a second file", file=sys.stderr)
            return 2
        suspect = _load_stamp(None, stdin=True)
    elif args.suspect == "-":
        suspect = _load_stamp(None, stdin=True)
    else:
        if not args.suspect:
            print("env-stamp: error: expected two stamp files (or --stdin)", file=sys.stderr)
            return 2
        suspect = _load_stamp(args.suspect)
    changes = diff_stamps(baseline, suspect)
    max_lines = None if args.all else args.max_lines
    if args.format == "json":
        print(render_json(changes))
    elif args.format == "markdown":
        print(render_markdown(changes, max_lines=max_lines))
    else:
        header = f"env-stamp diff: {args.baseline} vs {args.suspect or '<stdin>'}"
        print(render_terminal(changes, max_lines=max_lines, header=header))
    return 1 if changes else 0


def _cmd_bisect(args: argparse.Namespace) -> int:
    """Handle ``env-stamp bisect``."""
    baseline = _load_stamp(args.baseline)
    if not args.quiet:
        target = f" (from {args.venv})" if args.venv else ""
        print(f"capturing suspect environment{target} ...", file=sys.stderr)
    suspect = capture(venv=args.venv)
    bisector = Bisector(
        test_cmd=args.test,
        baseline=baseline,
        suspect=suspect,
        python_bin=args.python,
        find_links=args.find_links,
        max_runs=args.max_runs,
        timeout=args.timeout,
        workdir=args.workdir,
        keep=args.keep,
        prefer_uv=not args.force_pip,
        parallel=args.parallel,
        quiet=args.quiet,
    )
    report = bisector.run()
    print(report.render(verbose=args.verbose))
    return report.exit_code


def build_parser() -> argparse.ArgumentParser:
    """Build the ``env-stamp`` argument parser (documented in --help)."""
    parser = argparse.ArgumentParser(description="Reproducible environment fingerprints: capture, diff, bisect.")
    parser.add_argument(
        "-v",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="show program's version number and exit",
    )
    subparsers = parser.add_subparsers(dest="command")
    sub_0 = subparsers.add_parser("capture", help="fingerprint the current (or --venv) environment")
    sub_0.add_argument(
        "--out", "-o", type=Path, default=None, help="write the stamp JSON to this file (default: stdout)"
    )
    sub_0.add_argument(
        "-V", "--venv", type=Path, default=None, help="fingerprint the packages of this venv without activating it"
    )
    sub_0.add_argument(
        "-a",
        "--allow-values",
        default=",".join(sorted(SAFE_VALUE_KEYS)),
        help="comma-separated env names whose values may be recorded (default: TZ,LANG,PYTHONHASHSEED); replaces the default",
    )
    sub_0.add_argument(
        "-n",
        "--no-redact",
        action="store_true",
        default=False,
        help="record ALL env values (prints a warning; do not share the file)",
    )
    sub_0.add_argument(
        "-N",
        "--no-paths",
        action="store_true",
        default=False,
        help="strip editable/file:// package origins (leak safety)",
    )
    sub_0.add_argument(
        "-O",
        "--no-tools",
        action="store_true",
        default=False,
        help="skip probing external tool versions (pip/uv/gcc/...)",
    )
    sub_0.add_argument("--quiet", "-q", action="store_true", default=False, help="suppress summary output")
    sub_0.set_defaults(handler=_cmd_capture)
    sub_1 = subparsers.add_parser("diff", help="rank the differences between two stamps")
    sub_1.add_argument("baseline", help="path to the baseline (good) stamp JSON")
    sub_1.add_argument(
        "suspect", nargs="?", default=None, help="path to the suspect (broken) stamp JSON, or '-' for stdin"
    )
    sub_1.add_argument("-s", "--stdin", action="store_true", default=False, help="read the suspect stamp from stdin")
    sub_1.add_argument(
        "-f",
        "--format",
        choices=["terminal", "markdown", "json"],
        default="terminal",
        help="output renderer (default: terminal)",
    )
    sub_1.add_argument("-A", "--all", action="store_true", default=False, help="show every change, not just the top 10")
    sub_1.add_argument(
        "-m",
        "--max-lines",
        type=int,
        default=DEFAULT_MAX_DIFF_LINES,
        help=f"truncate to N lines (default: {DEFAULT_MAX_DIFF_LINES})",
    )
    sub_1.set_defaults(handler=_cmd_diff)
    sub_2 = subparsers.add_parser("bisect", help="find the smallest change set that flips a test to FAIL")
    sub_2.add_argument("-b", "--baseline", required=True, help="stamp of the environment where the test passes")
    sub_2.add_argument("-t", "--test", required=True, help="shell command; exit code 0 = PASS, anything else = FAIL")
    sub_2.add_argument(
        "-e", "--venv", type=Path, default=None, help="suspect venv to compare against (default: current environment)"
    )
    sub_2.add_argument(
        "-p", "--python", default=None, help="interpreter used to build candidate venvs (default: running python)"
    )
    sub_2.add_argument(
        "-F",
        "--find-links",
        action="append",
        default=[],
        metavar="DIR",
        help="local wheel directory; repeatable; implies --no-index (offline mode)",
    )
    sub_2.add_argument(
        "-M",
        "--max-runs",
        type=int,
        default=DEFAULT_MAX_RUNS,
        help=f"cap on test executions (default: {DEFAULT_MAX_RUNS})",
    )
    sub_2.add_argument(
        "-T", "--timeout", type=float, default=DEFAULT_TEST_TIMEOUT, help="per-test timeout in seconds (default: 900)"
    )
    sub_2.add_argument(
        "-w", "--workdir", type=Path, default=None, help="where throwaway venvs live (default: a fresh temp dir)"
    )
    sub_2.add_argument(
        "-P",
        "--parallel",
        action="store_true",
        default=False,
        help="run axis-level probes concurrently (each in its own venv)",
    )
    sub_2.add_argument(
        "-r", "--force-pip", action="store_true", default=False, help="use pip even when uv is available"
    )
    sub_2.add_argument("-k", "--keep", action="store_true", default=False, help="keep throwaway venvs for inspection")
    sub_2.add_argument(
        "-E", "--verbose", action="store_true", default=False, help="show tail of the failing test output"
    )
    sub_2.add_argument("--quiet", "-q", action="store_true", default=False, help="suppress progress logging")
    sub_2.set_defaults(handler=_cmd_bisect)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point; returns a process exit code (see module docstring)."""
    import subprocess

    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"env-stamp: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
