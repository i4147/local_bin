#!/data/data/com.termux/files/usr/bin/env python

"""Compare Python environments and dependency snapshots without changing them.

Supported file inputs:
- Requirements-style files with blank lines, full-line comments, and exact
  ``package==version`` pins. Package extras are accepted and ignored.
- Poetry ``poetry.lock`` files containing a ``[[package]]`` array with
  ``name`` and ``version`` fields.

Requirements options, URLs, editable installs, markers, ranges, and other
un-pinned requirements syntax are intentionally unsupported. This tool reports
differences as evidence to investigate; it does not determine the cause of a
failure.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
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

_REQUIREMENT_RE = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9._-]*)"
    r"(?:\[[A-Za-z0-9._,-]+\])?"
    r"\s*==\s*([^\s;#]+)$"
)


def normalize_package_name(name: str) -> str:
    """Normalize a package name using the standard separator-insensitive rule."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _add_package(packages: dict[str, str], name: str, version: str, where: str) -> None:
    normalized = normalize_package_name(name)
    if normalized in packages:
        raise EnvDiffError(f"{where}: duplicate package name after normalization: {name!r}")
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
            raise EnvDiffError(
                f"{source}:{line_number}: unsupported requirement syntax; "
                "expected an exact pin such as 'requests==2.31.0'"
            )
        name, version = match.groups()
        _add_package(packages, name, version, f"{source}:{line_number}")

    return packages


def _load_toml_module() -> Any:
    """Return tomllib or the optional Python 3.10 tomli compatibility module."""
    try:
        import tomllib  # type: ignore[import-not-found]

        return tomllib
    except ModuleNotFoundError:
        try:
            import tomli  # type: ignore[import-not-found]

            return tomli
        except ModuleNotFoundError as exc:
            raise EnvDiffError(
                "Reading poetry.lock on Python 3.10 requires 'tomli'; install it with: python -m pip install tomli"
            ) from exc


def _parse_poetry_lock(text: str, source: str) -> dict[str, str]:
    toml = _load_toml_module()
    try:
        data = toml.loads(text)
    except Exception as exc:
        raise EnvDiffError(f"{source}: invalid TOML: {exc}") from exc

    entries = data.get("package")
    if not isinstance(entries, list):
        raise EnvDiffError(f"{source}: expected Poetry lock data with one or more '[[package]]' entries")

    packages: dict[str, str] = {}
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            raise EnvDiffError(f"{source}: package entry {index} is not a table")
        name, version = entry.get("name"), entry.get("version")
        if not isinstance(name, str) or not name or not isinstance(version, str) or not version:
            raise EnvDiffError(f"{source}: package entry {index} needs non-empty string 'name' and 'version' fields")
        _add_package(packages, name, version, f"{source}: package entry {index}")

    return packages


def _read_file(path_text: str) -> Snapshot:
    path = Path(path_text)
    source = str(path)

    if not path.is_file():
        raise EnvDiffError(f"{source}: file does not exist or is not a regular file")

    filename = path.name.lower()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise EnvDiffError(f"{source}: cannot read UTF-8 input: {exc}") from exc

    if filename == "poetry.lock":
        packages = _parse_poetry_lock(text, source)
        format_name = "Poetry lockfile"
    elif path.suffix.lower() in {".txt", ".in", ".requirements"}:
        packages = _parse_requirements(text, source)
        format_name = "requirements-style file"
    else:
        raise EnvDiffError(
            f"{source}: unsupported file format. Supported formats are "
            "pinned requirements-style .txt/.in/.requirements files and "
            "Poetry files named exactly 'poetry.lock'."
        )

    return Snapshot(
        source=source,
        packages=packages,
        python=None,
        limitations=(f"Parsed as {format_name}; Python version and implementation are not recorded in this snapshot.",),
    )


def _interpreter_path(environment: Path) -> Path:
    """Locate the platform-specific Python executable in a virtual environment."""
    import os

    candidates = (
        (environment / "Scripts" / "python.exe", environment / "bin" / "python")
        if os.name == "nt"
        else (environment / "bin" / "python", environment / "Scripts" / "python.exe")
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise EnvDiffError(
        f"{environment}: could not find a Python interpreter (expected bin/python or Scripts/python.exe)"
    )


def _subprocess_environment() -> dict[str, str]:
    """Pass only a small platform-required environment allowlist to the child."""
    import os

    allowed = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP")
    return {key: os.environ[key] for key in allowed if key in os.environ}


def _inspect_environment(path_text: str, timeout: float) -> Snapshot:
    import json
    import subprocess

    environment = Path(path_text)
    if not environment.is_dir():
        raise EnvDiffError(f"{environment}: virtual environment directory not found")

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
        raise EnvDiffError(f"{interpreter}: inspection timed out after {timeout:g} seconds") from exc
    except OSError as exc:
        raise EnvDiffError(f"{interpreter}: could not start interpreter: {exc}") from exc

    if result.returncode != 0:
        detail = result.stderr.strip() or "no error output"
        raise EnvDiffError(f"{interpreter}: inspection failed with exit code {result.returncode}: {detail}")

    try:
        payload: Any = json.loads(result.stdout)
        implementation = payload["implementation"]
        version = payload["version"]
        distributions = payload["packages"]
        if not isinstance(implementation, str) or not isinstance(version, str):
            raise ValueError("invalid Python implementation or version")
        if not isinstance(distributions, list):
            raise ValueError("invalid package list")
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise EnvDiffError(f"{interpreter}: inspection returned invalid data: {exc}") from exc

    packages: dict[str, str] = {}
    for index, distribution in enumerate(distributions, start=1):
        if not isinstance(distribution, dict):
            raise EnvDiffError(f"{interpreter}: invalid distribution record {index}")
        name, package_version = distribution.get("name"), distribution.get("version")
        if not isinstance(name, str) or not name:
            # Some metadata may omit a name; skip it rather than invent one.
            continue
        if not isinstance(package_version, str):
            raise EnvDiffError(f"{interpreter}: distribution {name!r} has no valid version")
        _add_package(packages, name, package_version, str(interpreter))

    return Snapshot(
        source=f"virtual environment: {environment}",
        packages=packages,
        python=PythonInfo(implementation=implementation, version=version),
        limitations=(
            "Package inventory comes from importlib.metadata; editable or "
            "otherwise incomplete distribution metadata may not be represented.",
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
            {
                "name": item.name,
                "left_version": item.left_version,
                "right_version": item.right_version,
            }
            for item in items
        ]

    return {
        "schema_version": 1,
        "inputs": {
            "left": comparison.left.source,
            "right": comparison.right.source,
        },
        "python": {
            "left": (
                {
                    "implementation": comparison.left.python.implementation,
                    "version": comparison.left.python.version,
                }
                if comparison.left.python
                else None
            ),
            "right": (
                {
                    "implementation": comparison.right.python.implementation,
                    "version": comparison.right.python.version,
                }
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
        "limitations": {
            "left": list(comparison.left.limitations),
            "right": list(comparison.right.limitations),
        },
    }


def _format_text(comparison: Comparison) -> str:
    lines = [
        f"Left:  {comparison.left.source}",
        f"Right: {comparison.right.source}",
    ]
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
        f"Summary: {total} package difference(s) "
        f"({len(comparison.added)} added, {len(comparison.removed)} removed, "
        f"{len(comparison.changed)} version-changed).",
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
    compare_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="print schema-versioned JSON only to stdout",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the CLI and return a documented ExitCode value."""
    import json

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
