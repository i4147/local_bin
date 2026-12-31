#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: envdiff.py compares Python environments and dependency snapshots.

PURPOSE & SCOPE
- Implement a single-file Python 3.11+ CLI (prog "envdiff") that compares two sides, each
  being either a virtual environment directory (inspected live via its Python
  interpreter) or a dependency snapshot file (pinned requirements-style .txt/.in/
  .requirements, or Poetry poetry.lock), and reports added/removed/version-changed
  packages plus Python implementation/version differences. Read-only; it presents
  differences as evidence to investigate, never a diagnosis.
- Shebang "#!/data/data/com.termux/files/usr/bin/env python" (Linux/Termux).
- Stdlib: argparse, dataclasses.dataclass, enum.IntEnum, json, os, pathlib.Path, re,
  sys, typing Any; "from __future__ import annotations"; subprocess imported lazily in
  the inspector; tomllib (with optional tomli fallback) loaded lazily for Poetry locks.

PUBLIC INTERFACE (exact)
- class ExitCode(IntEnum): SUCCESS = 0; INPUT_ERROR = 2; INSPECTION_ERROR = 3.
- class EnvDiffError(Exception): actionable input or inspection error.
- @dataclass(frozen=True) PythonInfo: implementation: str; version: str.
- @dataclass(frozen=True) Snapshot: source: str; packages: dict[str, str];
  python: PythonInfo | None; limitations: tuple[str, ...].
- @dataclass(frozen=True) PackageChange: name: str; left_version: str | None;
  right_version: str | None.
- @dataclass(frozen=True) Comparison: left: Snapshot; right: Snapshot;
  added: tuple[PackageChange, ...]; removed: tuple[PackageChange, ...];
  changed: tuple[PackageChange, ...].
- _INSPECTION_SCRIPT: str = a raw string containing a small Python program run inside
  the target interpreter with -I: it imports importlib.metadata, json, platform, sys
  and prints json.dumps of {"implementation": platform.python_implementation(),
  "version": ".".join of the first three sys.version_info parts, "packages": [{"name":
  dist.metadata.get("Name"), "version": dist.version} for every
  importlib.metadata.distributions() entry]}.
- _REQUIREMENT_RE = re.compile with pattern ^([A-Za-z0-9][A-Za-z0-9._-]*) followed by an
  optional extras group (?:\[[A-Za-z0-9._,-]+\])?, then \s*==\s* and the version capture
  ([^\s;#]+)$ (the pattern is written in the source as adjacent string literals).
- def normalize_package_name(name: str) -> str: re.sub(r"[-_.]+", "-", name).lower().
- def _add_package(packages: dict[str, str], name: str, version: str, where: str)
  -> None: insert under the normalized name; a duplicate after normalization raises
  EnvDiffError(f"{where}: duplicate package name after normalization: {name!r}").
- def _parse_requirements(text: str, source: str) -> dict[str, str]: per line
  (1-based numbering): strip; skip blank lines and full-line "#" comments; strip a
  trailing comment via re.split(r"\s+#", line, maxsplit=1)[0].strip(); the remainder
  must fullmatch _REQUIREMENT_RE (extras are matched but ignored); otherwise
  EnvDiffError(f"{source}:{line_number}: unsupported requirement syntax; expected an
  exact pin such as 'requests==2.31.0'"). Adds each pin with where
  f"{source}:{line_number}".
- def _load_toml_module() -> Any: return tomllib when importable; otherwise try the
  third-party tomli; when neither is available raise EnvDiffError("Reading poetry.lock
  on Python 3.10 requires 'tomli'; install it with: python -m pip install tomli").
- def _parse_poetry_lock(text: str, source: str) -> dict[str, str]: parse with the
  TOML module (any parse error -> EnvDiffError(f"{source}: invalid TOML: {exc}"));
  data["package"] must be a list (else EnvDiffError(f"{source}: expected Poetry lock
  data with one or more '[[package]]' entries")); each entry must be a table
  (f"{source}: package entry {index} is not a table") with non-empty string "name" and
  "version" fields (f"{source}: package entry {index} needs non-empty string 'name'
  and 'version' fields"); added with where f"{source}: package entry {index}".
- def _read_file(path_text: str) -> Snapshot: the path must be an existing regular
  file (EnvDiffError "{source}: file does not exist or is not a regular file") and
  readable as UTF-8 ("{source}: cannot read UTF-8 input: {exc}"). Files named exactly
  "poetry.lock" (lowercased comparison) parse as "Poetry lockfile"; files with suffix
  .txt/.in/.requirements (lowercased) parse as "requirements-style file"; anything
  else raises EnvDiffError("{source}: unsupported file format. Supported formats are
  pinned requirements-style .txt/.in/.requirements files and Poetry files named
  exactly 'poetry.lock'."). Returns Snapshot(source=str(path), packages, python=None,
  limitations=(f"Parsed as {format_name}; Python version and implementation are not
  recorded in this snapshot.",)).
- def _interpreter_path(environment: Path) -> Path: candidate executables are
  Scripts/python.exe then bin/python on Windows (os.name == "nt"), bin/python then
  Scripts/python.exe elsewhere; first existing file wins; otherwise EnvDiffError(
  f"{environment}: could not find a Python interpreter (expected bin/python or
  Scripts/python.exe)").
- def _subprocess_environment() -> dict[str, str]: pass through only SYSTEMROOT,
  WINDIR, TEMP, TMP when present in os.environ.
- def _inspect_environment(path_text: str, timeout: float) -> Snapshot: the directory
  must exist ("{environment}: virtual environment directory not found"); run
  [interpreter, "-I", "-c", _INSPECTION_SCRIPT] with check=False, capture_output=True,
  text=True, timeout, and the allowlisted env. TimeoutExpired -> EnvDiffError(
  f"{interpreter}: inspection timed out after {timeout:g} seconds"); OSError ->
  "{interpreter}: could not start interpreter: {exc}"; non-zero exit ->
  "{interpreter}: inspection failed with exit code {code}: {stderr or 'no error
  output'}". The stdout JSON must have string "implementation" and "version" and a
  list "packages" (JSON/Key/Type/Value errors -> "{interpreter}: inspection returned
  invalid data: {exc}"). Distribution records must be dicts; records without a
  non-empty string name are skipped; a non-string version raises "{interpreter}:
  distribution {name!r} has no valid version". Returns Snapshot(source=f"virtual
  environment: {environment}", packages, python=PythonInfo(implementation, version),
  limitations=("Package inventory comes from importlib.metadata; editable or otherwise
  incomplete distribution metadata may not be represented.",)).
- def _compare(left: Snapshot, right: Snapshot) -> Comparison: added = names only in
  right (sorted) as PackageChange(name, None, right_version); removed = names only in
  left as PackageChange(name, left_version, None); changed = common names with
  different versions as PackageChange(name, left_version, right_version); all sorted
  by name.
- def _python_differs(comparison: Comparison) -> bool | None: None when either side
  lacks PythonInfo, else left != right.
- def _json_result(comparison: Comparison) -> dict[str, Any]: stable schema: {
  "schema_version": 1, "inputs": {"left": source, "right": source}, "python":
  {"left": {"implementation", "version"} or None, "right": ... or None, "differs":
  bool | None}, "packages": {"added"/"removed"/"changed": lists of {"name",
  "left_version", "right_version"}}, "summary": {"added", "removed", "changed",
  "total_differences"}, "hint": "These differences are candidates to investigate; the
  comparison does not establish that any difference caused a failure.",
  "limitations": {"left": [...], "right": [...]}}.
- def _format_text(comparison: Comparison) -> str: lines "Left:  {left source}" (two
  spaces) and "Right: {right source}"; when both Pythons are known: "Python: left
  {impl} {ver}; right {impl} {ver}" and "Python difference: yes|no", else "Python:
  unavailable for file snapshots"; blank line; three sections "Added on right (n):",
  "Removed on right (n):", "Version changed (n):" each listing "  (none)" or entries
  ("  {name} {right_version}" for added, "  {name} {left_version}" for removed,
  "  {name}: {left_version} -> {right_version}" for changed); then a blank line,
  "Summary: {total} package difference(s) ({a} added, {r} removed, {c}
  version-changed).", "Hint: Differences are candidates to investigate, not proof of
  cause.", blank, "Limitations:", and per-side "  {left|right}: {limitation}" lines.
- def _build_parser() -> argparse.ArgumentParser and def main(argv: list[str] | None
  = None) -> int; entry guard raise SystemExit(main()).

CLI SURFACE
- prog="envdiff", description "Compare Python environments or supported dependency
  snapshots. Differences are evidence to investigate, not a diagnosis."; subparsers
  dest="command", required=True.
- Subcommand "compare" (help "compare two environments or two supported files",
  description "Each side must specify exactly one of --left-env/--left-file and
  --right-env/--right-file. Supported files: pinned requirements syntax in
  .txt/.in/.requirements files, and Poetry poetry.lock.").
- Left side (mutually exclusive, required): -l/--left-env metavar="PATH" help "left
  virtual environment"; -L/--left-file metavar="PATH" help "left dependency snapshot".
- Right side (mutually exclusive, required): -r/--right-env metavar="PATH" help
  "right virtual environment"; -R/--right-file metavar="PATH" help "right dependency
  snapshot".
- -t/--timeout: type=float, default=10.0, metavar="SECONDS", help "maximum time for
  each interpreter inspection (default: 10)".
- -j/--json: store_true, help "print schema-versioned JSON only to stdout".

MAIN FLOW & EXIT CODES
- A non-positive --timeout prints "envdiff: --timeout must be greater than zero" to
  stderr and returns INPUT_ERROR (2).
- Load left/right snapshots (env inspection when the -env flag is set, file parsing
  otherwise) and compare inside one try; EnvDiffError prints "envdiff: {exc}" to
  stderr and returns INSPECTION_ERROR (3) when either side was an environment,
  otherwise INPUT_ERROR (2).
- Output: with -j print json.dumps(result, indent=2, sort_keys=True); otherwise the
  text report. Both go to stdout. Return SUCCESS (0).

EDGE CASES & ERROR HANDLING
- Requirements files may contain blank lines, full-line comments, and whitespace-
  separated trailing comments; options, URLs, editable installs, markers, and version
  ranges are rejected with the exact unsupported-syntax message. Extras like
  "pkg[extra]==1.0" are accepted and ignored.
- Duplicate package names (after normalization) in any input are hard errors naming
  the location.
- Missing/unreadable files, unknown formats, missing venv directories, missing
  interpreters, inspection timeouts, and malformed inspection output are EnvDiffError
  with the exact messages above.
- Distributions without a name in metadata are skipped, not errors.
- File snapshots have python=None, so python.different JSON and the text report say
  Python is unavailable.

NON-FUNCTIONAL
- Read-only: never installs, writes, or modifies anything; child interpreters run
  with -I (isolated) and a minimal env allowlist. JSON output is schema-versioned
  (1) and key-sorted for stable diffs. Deterministic: all name lists sorted."""

from __future__ import annotations
import argparse
from dataclasses import dataclass
from enum import IntEnum
import json
import os
from pathlib import Path
import re
import sys
from typing import Any


class ExitCode(IntEnum):
    """Documented process result codes returned by envdiff.

    SUCCESS: Comparison completed successfully.
    INPUT_ERROR: An input is unsupported, missing, unreadable, or malformed.
    INSPECTION_ERROR: A virtual environment interpreter failed inspection.
    """

    SUCCESS = 0
    INPUT_ERROR = 2
    INSPECTION_ERROR = 3


class EnvDiffError(Exception):
    """An actionable input or inspection error."""


@dataclass(frozen=True)
class PythonInfo:
    """Python implementation and version, when available."""

    implementation: str
    version: str


@dataclass(frozen=True)
class Snapshot:
    """Normalized package snapshot and its provenance."""

    source: str
    packages: dict[str, str]
    python: PythonInfo | None
    limitations: tuple[str, ...]


@dataclass(frozen=True)
class PackageChange:
    """A package added, removed, or changed between snapshots."""

    name: str
    left_version: str | None
    right_version: str | None


@dataclass(frozen=True)
class Comparison:
    """Structured comparison result."""

    left: Snapshot
    right: Snapshot
    added: tuple[PackageChange, ...]
    removed: tuple[PackageChange, ...]
    changed: tuple[PackageChange, ...]


_INSPECTION_SCRIPT: str = r"""
import importlib.metadata
import json
import platform
import sys

print(json.dumps({
    "implementation": platform.python_implementation(),
    "version": ".".join(str(part) for part in sys.version_info[:3]),
    "packages": [
        {"name": dist.metadata.get("Name"), "version": dist.version}
        for dist in importlib.metadata.distributions()
    ],
}))
"""

_REQUIREMENT_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)" r"(?:\[[A-Za-z0-9._,-]+\])?" r"\s*==\s*([^\s;#]+)$")


def normalize_package_name(name: str) -> str:
    """Normalize a package name using the standard separator-insensitive rule."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _add_package(packages: dict[str, str], name: str, version: str, where: str) -> None:
    normalized = normalize_package_name(name)
    if normalized in packages:
        msg = f"{where}: duplicate package name after normalization: {name!r}"
        raise EnvDiffError(msg)
    packages[normalized] = version


def _parse_requirements(text: str, source: str) -> dict[str, str]:
    packages: dict[str, str] = {}

    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        # Permit a trailing comment separated from a pin by whitespace.
        line = re.split(r"\s+#", line, maxsplit=1)[0].strip()
        match = _REQUIREMENT_RE.fullmatch(line)
        if match is None:
            msg = (
                f"{source}:{line_number}: unsupported requirement syntax; "
                "expected an exact pin such as 'requests==2.31.0'"
            )
            raise EnvDiffError(msg)
        name, version = match.groups()
        _add_package(packages, name, version, f"{source}:{line_number}")

    return packages


def _load_toml_module() -> Any:
    """Return tomllib or the optional Python 3.10 tomli compatibility module."""
    import tomllib

    import tomli

    try:
        return tomllib
    except ModuleNotFoundError:
        try:
            return tomli
        except ModuleNotFoundError as exc:
            msg = "Reading poetry.lock on Python 3.10 requires 'tomli'; install it with: python -m pip install tomli"
            raise EnvDiffError(msg) from exc


def _parse_poetry_lock(text: str, source: str) -> dict[str, str]:
    toml = _load_toml_module()
    try:
        data = toml.loads(text)
    except Exception as exc:
        msg = f"{source}: invalid TOML: {exc}"
        raise EnvDiffError(msg) from exc

    entries = data.get("package")
    if not isinstance(entries, list):
        msg = f"{source}: expected Poetry lock data with one or more '[[package]]' entries"
        raise EnvDiffError(msg)

    packages: dict[str, str] = {}
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            msg = f"{source}: package entry {index} is not a table"
            raise EnvDiffError(msg)
        name, version = entry.get("name"), entry.get("version")
        if not isinstance(name, str) or not name or not isinstance(version, str) or not version:
            msg = f"{source}: package entry {index} needs non-empty string 'name' and 'version' fields"
            raise EnvDiffError(msg)
        _add_package(packages, name, version, f"{source}: package entry {index}")

    return packages


def _read_file(path_text: str) -> Snapshot:
    path = Path(path_text)
    source = str(path)

    if not path.is_file():
        msg = f"{source}: file does not exist or is not a regular file"
        raise EnvDiffError(msg)

    filename = path.name.lower()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        msg = f"{source}: cannot read UTF-8 input: {exc}"
        raise EnvDiffError(msg) from exc

    if filename == "poetry.lock":
        packages = _parse_poetry_lock(text, source)
        format_name = "Poetry lockfile"
    elif path.suffix.lower() in {".txt", ".in", ".requirements"}:
        packages = _parse_requirements(text, source)
        format_name = "requirements-style file"
    else:
        msg = (
            f"{source}: unsupported file format. Supported formats are "
            "pinned requirements-style .txt/.in/.requirements files and "
            "Poetry files named exactly 'poetry.lock'."
        )
        raise EnvDiffError(msg)

    return Snapshot(
        source=source,
        packages=packages,
        python=None,
        limitations=(f"Parsed as {format_name}; Python version and implementation are not recorded in this snapshot.",),
    )


def _interpreter_path(environment: Path) -> Path:
    """Locate the platform-specific Python executable in a virtual environment."""

    candidates = (
        (environment / "Scripts" / "python.exe", environment / "bin" / "python")
        if os.name == "nt"
        else (environment / "bin" / "python", environment / "Scripts" / "python.exe")
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    msg = f"{environment}: could not find a Python interpreter (expected bin/python or Scripts/python.exe)"
    raise EnvDiffError(msg)


def _subprocess_environment() -> dict[str, str]:
    """Pass only a small platform-required environment allowlist to the child."""

    allowed = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP")
    return {key: os.environ[key] for key in allowed if key in os.environ}


def _inspect_environment(path_text: str, timeout: float) -> Snapshot:

    import subprocess

    environment = Path(path_text)
    if not environment.is_dir():
        msg = f"{environment}: virtual environment directory not found"
        raise EnvDiffError(msg)

    interpreter = _interpreter_path(environment)
    try:
        result = subprocess.run(
            [str(interpreter), "-I", "-c", _INSPECTION_SCRIPT],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_subprocess_environment(),
        )
    except subprocess.TimeoutExpired as exc:
        msg = f"{interpreter}: inspection timed out after {timeout:g} seconds"
        raise EnvDiffError(msg) from exc
    except OSError as exc:
        msg = f"{interpreter}: could not start interpreter: {exc}"
        raise EnvDiffError(msg) from exc

    if result.returncode != 0:
        detail = result.stderr.strip() or "no error output"
        msg = f"{interpreter}: inspection failed with exit code {result.returncode}: {detail}"
        raise EnvDiffError(msg)

    try:
        payload: Any = json.loads(result.stdout)
        implementation = payload["implementation"]
        version = payload["version"]
        distributions = payload["packages"]
        if not isinstance(implementation, str) or not isinstance(version, str):
            msg = "invalid Python implementation or version"
            raise ValueError(msg)
        if not isinstance(distributions, list):
            msg = "invalid package list"
            raise ValueError(msg)
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        msg = f"{interpreter}: inspection returned invalid data: {exc}"
        raise EnvDiffError(msg) from exc

    packages: dict[str, str] = {}
    for index, distribution in enumerate(distributions, start=1):
        if not isinstance(distribution, dict):
            msg = f"{interpreter}: invalid distribution record {index}"
            raise EnvDiffError(msg)
        name, package_version = distribution.get("name"), distribution.get("version")
        if not isinstance(name, str) or not name:
            # Some metadata may omit a name; skip it rather than invent one.
            continue
        if not isinstance(package_version, str):
            msg = f"{interpreter}: distribution {name!r} has no valid version"
            raise EnvDiffError(msg)
        _add_package(packages, name, package_version, str(interpreter))

    return Snapshot(
        source=f"virtual environment: {environment}",
        packages=packages,
        python=PythonInfo(implementation=implementation, version=version),
        limitations=(
            (
                "Package inventory comes from importlib.metadata; editable or "
                "otherwise incomplete distribution metadata may not be represented."
            ),
        ),
    )


def _compare(left: Snapshot, right: Snapshot) -> Comparison:
    left_names, right_names = set(left.packages), set(right.packages)

    added = tuple(PackageChange(name, None, right.packages[name]) for name in sorted(right_names - left_names))
    removed = tuple(PackageChange(name, left.packages[name], None) for name in sorted(left_names - right_names))
    changed = tuple(
        PackageChange(name, left.packages[name], right.packages[name])
        for name in sorted(left_names & right_names)
        if left.packages[name] != right.packages[name]
    )

    return Comparison(left, right, added, removed, changed)


def _python_differs(comparison: Comparison) -> bool | None:
    left_python, right_python = comparison.left.python, comparison.right.python
    if left_python is None or right_python is None:
        return None
    return left_python != right_python


def _json_result(comparison: Comparison) -> dict[str, Any]:
    """Build the stable version-1 JSON output schema."""
    python_differs = _python_differs(comparison)

    def changes(items: tuple[PackageChange, ...]) -> list[dict[str, str | None]]:
        return [
            {"name": item.name, "left_version": item.left_version, "right_version": item.right_version}
            for item in items
        ]

    return {
        "schema_version": 1,
        "inputs": {"left": comparison.left.source, "right": comparison.right.source},
        "python": {
            "left": (
                {"implementation": comparison.left.python.implementation, "version": comparison.left.python.version}
                if comparison.left.python
                else None
            ),
            "right": (
                {"implementation": comparison.right.python.implementation, "version": comparison.right.python.version}
                if comparison.right.python
                else None
            ),
            "differs": python_differs,
        },
        "packages": {
            "added": changes(comparison.added),
            "removed": changes(comparison.removed),
            "changed": changes(comparison.changed),
        },
        "summary": {
            "added": len(comparison.added),
            "removed": len(comparison.removed),
            "changed": len(comparison.changed),
            "total_differences": (len(comparison.added) + len(comparison.removed) + len(comparison.changed)),
        },
        "hint": (
            "These differences are candidates to investigate; the comparison "
            "does not establish that any difference caused a failure."
        ),
        "limitations": {"left": list(comparison.left.limitations), "right": list(comparison.right.limitations)},
    }


def _format_text(comparison: Comparison) -> str:
    lines = [f"Left:  {comparison.left.source}", f"Right: {comparison.right.source}"]
    python_differs = _python_differs(comparison)

    if comparison.left.python and comparison.right.python:
        left_python, right_python = comparison.left.python, comparison.right.python
        lines.append(
            f"Python: left {left_python.implementation} {left_python.version}; "
            f"right {right_python.implementation} {right_python.version}"
        )
        lines.append("Python difference: " + ("yes" if python_differs else "no"))
    else:
        lines.append("Python: unavailable for file snapshots")

    lines.append("")
    sections = (
        ("Added on right", comparison.added, "right_version"),
        ("Removed on right", comparison.removed, "left_version"),
        ("Version changed", comparison.changed, None),
    )
    for title, items, version_field in sections:
        lines.append(f"{title} ({len(items)}):")
        if not items:
            lines.append("  (none)")
        for item in items:
            if version_field == "right_version":
                lines.append(f"  {item.name} {item.right_version}")
            elif version_field == "left_version":
                lines.append(f"  {item.name} {item.left_version}")
            else:
                lines.append(f"  {item.name}: {item.left_version} -> {item.right_version}")

    total = len(comparison.added) + len(comparison.removed) + len(comparison.changed)
    lines.extend([
        "",
        (
            f"Summary: {total} package difference(s) "
            f"({len(comparison.added)} added, {len(comparison.removed)} removed, "
            f"{len(comparison.changed)} version-changed)."
        ),
        "Hint: Differences are candidates to investigate, not proof of cause.",
        "",
        "Limitations:",
    ])
    for side, snapshot in (("left", comparison.left), ("right", comparison.right)):
        for limitation in snapshot.limitations:
            lines.append(f"  {side}: {limitation}")

    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="envdiff",
        description=(
            "Compare Python environments or supported dependency snapshots. "
            "Differences are evidence to investigate, not a diagnosis."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    compare_parser = subparsers.add_parser(
        "compare",
        help="compare two environments or two supported files",
        description=(
            "Each side must specify exactly one of --left-env/--left-file and "
            "--right-env/--right-file. Supported files: pinned requirements "
            "syntax in .txt/.in/.requirements files, and Poetry poetry.lock."
        ),
    )

    left = compare_parser.add_mutually_exclusive_group(required=True)
    left.add_argument("-l", "--left-env", metavar="PATH", help="left virtual environment")
    left.add_argument("-L", "--left-file", metavar="PATH", help="left dependency snapshot")

    right = compare_parser.add_mutually_exclusive_group(required=True)
    right.add_argument("-r", "--right-env", metavar="PATH", help="right virtual environment")
    right.add_argument("-R", "--right-file", metavar="PATH", help="right dependency snapshot")

    compare_parser.add_argument(
        "-t",
        "--timeout",
        type=float,
        default=10.0,
        metavar="SECONDS",
        help="maximum time for each interpreter inspection (default: 10)",
    )
    compare_parser.add_argument("-j", "--json", action="store_true", help="print schema-versioned JSON only to stdout")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the CLI and return a documented ExitCode value."""

    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.timeout <= 0:
        print("envdiff: --timeout must be greater than zero", file=sys.stderr)
        return int(ExitCode.INPUT_ERROR)

    try:
        left = _inspect_environment(args.left_env, args.timeout) if args.left_env else _read_file(args.left_file)
        right = _inspect_environment(args.right_env, args.timeout) if args.right_env else _read_file(args.right_file)
        comparison = _compare(left, right)
    except EnvDiffError as exc:
        print(f"envdiff: {exc}", file=sys.stderr)
        return int(ExitCode.INSPECTION_ERROR if args.left_env or args.right_env else ExitCode.INPUT_ERROR)

    if args.json:
        print(json.dumps(_json_result(comparison), indent=2, sort_keys=True))
    else:
        print(_format_text(comparison))
    return int(ExitCode.SUCCESS)


if __name__ == "__main__":
    raise SystemExit(main())
