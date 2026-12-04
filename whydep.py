#!/data/data/com.termux/files/usr/bin/env python
"""whydep - Explain why an installed Python package is present."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from typing import Iterable, Iterator, Sequence
from urllib.parse import urlsplit
import importlib.metadata as metadata
import os
import platform
from packaging.markers import Marker
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version


# ---------------------------------------------------------------------------
# Exit codes
# ---------------------------------------------------------------------------

EXIT_OK: int = 0
EXIT_NOT_INSTALLED: int = 1
EXIT_ANALYSIS_ERROR: int = 2
EXIT_USAGE_ERROR: int = 3


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DependencyEdge:
    """A declared dependency from one distribution to another."""

    required_name: str
    requirement: str
    marker_applies: bool
    marker_text: str | None
    extras_requested: tuple[str, ...] = ()
    evidence: str = "installed metadata"


@dataclass
class DistributionInfo:
    """Metadata for one installed distribution."""

    name: str
    version: str | None
    edges: list[DependencyEdge] = field(default_factory=list)
    metadata_errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DirectDeclaration:
    """A direct dependency declared in project metadata."""

    name: str
    requirement: str
    source: str
    marker_applies: bool
    marker_text: str | None
    extras: tuple[str, ...] = ()
    metadata_error: str | None = None


@dataclass
class AnalysisResult:
    """Complete result for one package."""

    requested_name: str
    normalized_name: str
    installed: bool
    version: str | None
    status: str
    direct_declarations: list[DirectDeclaration]
    chains: list[list[str]]
    missing_parents: list[str]
    cycles: list[list[str]]
    warnings: list[str]
    ambiguous_matches: list[str]
    evidence: list[str]
    python_executable: str
    python_version: str
    environment_markers: dict[str, str]

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "query": self.requested_name,
            "package": {
                "normalized_name": self.normalized_name,
                "installed": self.installed,
                "version": self.version,
            },
            "status": self.status,
            "python": {
                "executable": self.python_executable,
                "version": self.python_version,
            },
            "environment_markers": self.environment_markers,
            "direct_declarations": [
                {
                    "name": declaration.name,
                    "requirement": declaration.requirement,
                    "source": declaration.source,
                    "marker_applies": declaration.marker_applies,
                    "marker_text": declaration.marker_text,
                    "extras": list(declaration.extras),
                    "metadata_error": declaration.metadata_error,
                }
                for declaration in self.direct_declarations
            ],
            "chains": [list(chain) for chain in self.chains],
            "missing_parents": list(self.missing_parents),
            "cycles": [list(cycle) for cycle in self.cycles],
            "warnings": list(self.warnings),
            "ambiguous_matches": list(self.ambiguous_matches),
            "evidence": list(self.evidence),
        }


# ---------------------------------------------------------------------------
# Name and marker helpers
# ---------------------------------------------------------------------------


def normalize_name(name: str) -> str:
    """Normalize a distribution name per Python packaging rules."""
    return canonicalize_name(name)


def is_marker_active(marker_text: str | None) -> tuple[bool, str | None]:
    """Evaluate a marker against the current process or target subprocess."""
    if marker_text is None:
        return True, None

    try:
        marker = Marker(marker_text)
        return marker.evaluate(), marker_text
    except Exception as exc:
        return False, f"{marker_text} (could not evaluate: {exc})"


def get_environment_markers(python_executable: str) -> dict[str, str]:
    """
    Return marker variables from the active process or an explicitly selected
    interpreter.
    """
    code = r"""
import json
import os
import platform
import sys
from importlib.metadata import packages_distributions
try:
    from packaging.markers import default_environment
    markers = default_environment()
except Exception:
    markers = {
        "python_version": platform.python_version(),
        "python_full_version": platform.python_version(),
        "implementation_name": getattr(sys.implementation, "name", ""),
        "implementation_version": platform.python_version(),
        "platform_system": platform.system(),
        "platform_machine": platform.machine(),
        "platform_python_implementation": platform.python_implementation(),
        "os_name": os.name,
        "sys_platform": sys.platform,
    }
print(json.dumps({
    "executable": sys.executable,
    "python_version": sys.version.split()[0],
    "markers": markers,
}))
"""

    if python_executable == sys.executable:
        markers = {
            "python_version": platform.python_version(),
            "python_full_version": platform.python_version(),
            "implementation_name": getattr(sys.implementation, "name", ""),
            "implementation_version": platform.python_version(),
            "platform_system": platform.system(),
            "platform_machine": platform.machine(),
            "platform_python_implementation": platform.python_implementation(),
            "os_name": os.name,
            "sys_platform": sys.platform,
        }
        return markers

    try:
        completed = subprocess.run(
            [python_executable, "-c", code],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        raise RuntimeError(f"could not execute interpreter {python_executable}: {exc}") from exc

    if completed.returncode != 0:
        detail = completed.stderr.strip() or "process exited without an error message"
        raise RuntimeError(f"target interpreter failed while collecting environment: {detail}")

    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("target interpreter returned invalid environment JSON") from exc

    return {str(key): str(value) for key, value in payload["markers"].items()}


# ---------------------------------------------------------------------------
# Installed distribution graph
# ---------------------------------------------------------------------------


def read_installed_distributions(python_executable: str) -> dict[str, DistributionInfo]:
    """
    Read installed distributions.

    The current interpreter uses importlib.metadata directly. A selected
    interpreter is queried using an argument-array subprocess.
    """
    if python_executable == sys.executable:
        return read_installed_distributions_current()

    code = r"""
import json
import importlib.metadata as metadata
from packaging.requirements import Requirement
from packaging.markers import Marker
from packaging.utils import canonicalize_name

records = []
for dist in metadata.distributions():
    name = dist.metadata.get("Name")
    if not name:
        continue
    item = {"name": canonicalize_name(name), "version": dist.version, "requirements": []}
    try:
        requirements = dist.requires or []
    except Exception as exc:
        item["metadata_errors"] = ["could not read Requires-Dist: %s" % exc]
        requirements = []
    for raw in requirements:
        try:
            req = Requirement(raw)
            marker_text = str(req.marker) if req.marker is not None else None
            marker_applies = True
            if req.marker is not None:
                try:
                    marker_applies = req.marker.evaluate()
                except Exception:
                    marker_applies = False
                    marker_text = marker_text + " (could not evaluate)"
            item["requirements"].append({
                "name": canonicalize_name(req.name),
                "requirement": str(req),
                "marker_applies": marker_applies,
                "marker_text": marker_text,
                "extras": sorted(req.extras),
            })
        except Exception as exc:
            item["requirements"].append({
                "name": None,
                "requirement": raw,
                "marker_applies": False,
                "marker_text": None,
                "extras": [],
                "parse_error": str(exc),
            })
    records.append(item)
print(json.dumps(records))
"""

    try:
        completed = subprocess.run(
            [python_executable, "-c", code],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        raise RuntimeError(f"could not execute interpreter {python_executable}: {exc}") from exc

    if completed.returncode != 0:
        detail = completed.stderr.strip() or "process exited without an error message"
        raise RuntimeError(f"could not inspect target interpreter: {detail}")

    try:
        records = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("target interpreter returned invalid metadata JSON") from exc

    graph: dict[str, DistributionInfo] = {}
    for record in records:
        name = str(record["name"])
        edges: list[DependencyEdge] = []
        errors: list[str] = list(record.get("metadata_errors", []))

        for raw_edge in record["requirements"]:
            if raw_edge.get("name") is None:
                errors.append(
                    f"malformed requirement {raw_edge['requirement']!r}: "
                    f"{raw_edge.get('parse_error', 'unknown parse error')}"
                )
                continue

            edges.append(
                DependencyEdge(
                    required_name=str(raw_edge["name"]),
                    requirement=str(raw_edge["requirement"]),
                    marker_applies=bool(raw_edge["marker_applies"]),
                    marker_text=raw_edge.get("marker_text"),
                    extras_requested=tuple(raw_edge.get("extras", [])),
                )
            )

        graph[name] = DistributionInfo(
            name=name,
            version=record.get("version"),
            edges=edges,
            metadata_errors=errors,
        )
    return graph


def read_installed_distributions_current() -> dict[str, DistributionInfo]:
    graph: dict[str, DistributionInfo] = {}

    for dist in metadata.distributions():
        raw_name = dist.metadata.get("Name")
        if not raw_name:
            continue

        name = normalize_name(raw_name)
        errors: list[str] = []

        try:
            raw_requirements = dist.requires or []
        except Exception as exc:
            raw_requirements = []
            errors.append(f"could not read Requires-Dist: {exc}")

        edges: list[DependencyEdge] = []
        for raw_requirement in raw_requirements:
            try:
                requirement = Requirement(raw_requirement)
                marker_text = str(requirement.marker) if requirement.marker is not None else None
                marker_applies = True
                if requirement.marker is not None:
                    try:
                        marker_applies = requirement.marker.evaluate()
                    except Exception as exc:
                        marker_applies = False
                        marker_text = f"{marker_text} (could not evaluate: {exc})"
            except Exception as exc:
                errors.append(f"malformed Requires-Dist {raw_requirement!r}: {exc}")
                continue

            required_name = normalize_name(requirement.name)
            edges.append(
                DependencyEdge(
                    required_name=required_name,
                    requirement=str(requirement),
                    marker_applies=marker_applies,
                    marker_text=marker_text,
                    extras_requested=tuple(sorted(requirement.extras)),
                )
            )

        graph[name] = DistributionInfo(
            name=name,
            version=dist.version,
            edges=edges,
            metadata_errors=errors,
        )

    return graph


# ---------------------------------------------------------------------------
# Direct dependency metadata
# ---------------------------------------------------------------------------


def parse_requirement_text(
    text: str,
    source: str,
) -> tuple[list[DirectDeclaration], list[str]]:
    declarations: list[DirectDeclaration] = []
    warnings: list[str] = []

    for line_number, original in enumerate(text.splitlines(), start=1):
        line = original.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("-", "git+", "http://", "https://", "svn+", "hg+", "bzr+", "file:")):
            warnings.append(f"{source}:{line_number}: unsupported requirements entry {original.strip()!r}")
            continue

        content = line.split("#", 1)[0].strip()
        if not content:
            continue

        try:
            requirement = Requirement(content)
        except Exception as exc:
            warnings.append(f"{source}:{line_number}: malformed requirement {content!r}: {exc}")
            continue

        marker_active, marker_description = is_marker_active(
            str(requirement.marker) if requirement.marker is not None else None
        )

        declarations.append(
            DirectDeclaration(
                name=normalize_name(requirement.name),
                requirement=str(requirement),
                source=source,
                marker_applies=marker_active,
                marker_text=marker_description,
                extras=tuple(sorted(requirement.extras)),
            )
        )

    return declarations, warnings


def read_requirements_txt(directory: Path) -> tuple[list[DirectDeclaration], list[str]]:
    path = directory / "requirements.txt"
    if not path.is_file():
        return [], []

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return [], [f"could not read {path}: {exc}"]

    declarations, warnings = parse_requirement_text(text, str(path))
    return declarations, warnings


def read_pyproject_toml(directory: Path) -> tuple[list[DirectDeclaration], list[str]]:
    path = directory / "pyproject.toml"
    if not path.is_file():
        return [], []

    try:
        import tomllib
    except ImportError:  # pragma: no cover - Python 3.10 lacks tomllib
        return [], ["pyproject.toml found, but TOML parsing requires Python 3.11+"]

    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except Exception as exc:
        return [], [f"could not parse {path}: {exc}"]

    declarations: list[DirectDeclaration] = []
    warnings: list[str] = []

    project = data.get("project")
    if isinstance(project, dict):
        dependencies = project.get("dependencies")
        if dependencies is None:
            pass
        elif isinstance(dependencies, list):
            for index, raw in enumerate(dependencies):
                if not isinstance(raw, str):
                    warnings.append(f"{path}: project.dependencies[{index}] is not a string")
                    continue
                parsed, parse_warnings = parse_requirement_text(
                    raw,
                    f"{path}:project.dependencies",
                )
                declarations.extend(parsed)
                warnings.extend(parse_warnings)
        else:
            warnings.append(f"{path}: project.dependencies is not an array")

    optional = project.get("optional-dependencies") if isinstance(project, dict) else None
    if isinstance(optional, dict):
        for group, entries in optional.items():
            if not isinstance(entries, list):
                warnings.append(f"{path}: optional-dependencies.{group} is not an array")
                continue
            for index, raw in enumerate(entries):
                if not isinstance(raw, str):
                    warnings.append(f"{path}: optional-dependencies.{group}[{index}] is not a string")
                    continue
                parsed, parse_warnings = parse_requirement_text(
                    raw,
                    f"{path}:optional-dependencies.{group}",
                )
                declarations.extend(parsed)
                warnings.extend(parse_warnings)

    # Poetry-style metadata is read when PEP 621 metadata is absent.
    if not declarations:
        poetry = data.get("tool", {}).get("poetry", {}) if isinstance(data.get("tool"), dict) else {}
        dependencies = poetry.get("dependencies") if isinstance(poetry, dict) else None
        if isinstance(dependencies, dict):
            python_constraint = dependencies.pop("python", None)
            del python_constraint
            for name, constraint in dependencies.items():
                if isinstance(constraint, str):
                    requirement_text = (
                        f"{name}{constraint if constraint.startswith(('>', '<', '=', '~', '!')) else ' ' + constraint}"
                    )
                elif isinstance(constraint, dict):
                    marker = constraint.get("markers")
                    requirement_text = name
                    if isinstance(marker, str):
                        requirement_text += f"; {marker}"
                else:
                    requirement_text = name

                parsed, parse_warnings = parse_requirement_text(
                    requirement_text,
                    f"{path}:tool.poetry.dependencies",
                )
                declarations.extend(parsed)
                warnings.extend(parse_warnings)

    return declarations, warnings


def read_direct_dependencies(directory: Path) -> tuple[list[DirectDeclaration], list[str]]:
    declarations: list[DirectDeclaration] = []
    warnings: list[str] = []

    pyproject_dependencies, pyproject_warnings = read_pyproject_toml(directory)
    requirements_dependencies, requirements_warnings = read_requirements_txt(directory)

    declarations.extend(pyproject_dependencies)
    declarations.extend(requirements_dependencies)
    warnings.extend(pyproject_warnings)
    warnings.extend(requirements_warnings)

    # Deduplicate equivalent declarations while preserving evidence.
    unique: dict[tuple[str, str, str], DirectDeclaration] = {}
    for declaration in declarations:
        key = (
            declaration.name,
            declaration.requirement,
            declaration.source,
        )
        unique[key] = declaration

    return list(unique.values()), warnings


# ---------------------------------------------------------------------------
# Graph analysis
# ---------------------------------------------------------------------------


def find_dependency_chains(
    target: str,
    direct_names: set[str],
    graph: dict[str, DistributionInfo],
) -> tuple[list[list[str]], list[str], list[list[str]]]:
    """
    Find active dependency chains from known project direct dependencies
    to the target. If no direct metadata is known, report unknown status
    rather than guessing that a package is orphaned.
    """
    chains: list[list[str]] = []
    missing_parents: set[str] = set()
    cycles: list[list[str]] = []

    def visit(
        node: str,
        chain: list[str],
        active: set[str],
    ) -> None:
        if node in active:
            cycle = chain + [node]
            if cycle not in cycles:
                cycles.append(cycle)
            return

        if node == target:
            if chain not in chains:
                chains.append(list(chain))
            return

        distribution = graph.get(node)
        if distribution is None:
            missing_parents.add(node)
            return

        for edge in distribution.edges:
            if not edge.marker_applies:
                continue
            next_node = edge.required_name
            visit(next_node, chain + [next_node], active | {node})

    for direct_name in sorted(direct_names):
        if direct_name in graph:
            visit(direct_name, [direct_name], set())
        else:
            missing_parents.add(direct_name)

    # Stable de-duplication and maximum useful length.
    unique_chains: list[list[str]] = []
    for chain in chains:
        if chain not in unique_chains:
            unique_chains.append(chain)
    unique_chains.sort(key=lambda chain: (len(chain), chain))

    unique_cycles: list[list[str]] = []
    for cycle in cycles:
        if cycle not in unique_cycles:
            unique_cycles.append(cycle)

    return (
        unique_chains,
        sorted(missing_parents),
        unique_cycles,
    )


def analyze(
    requested_name: str,
    python_executable: str,
    python_version: str,
    environment_markers: dict[str, str],
    project_directory: Path,
) -> AnalysisResult:
    normalized_requested = normalize_name(requested_name)
    graph = read_installed_distributions(python_executable)
    direct_declarations, warnings = read_direct_dependencies(project_directory)

    direct_names = {declaration.name for declaration in direct_declarations if declaration.marker_applies}

    evidence: list[str] = [
        f"installed metadata: {python_executable}",
        f"project metadata: {project_directory}",
    ]

    ambiguous_matches: list[str] = []
    requested = graph.get(normalized_requested)
    if requested is None:
        # importlib.metadata names can collide only if malformed metadata;
        # retain an explicit ambiguity report for any such collision.
        possible = [name for name in graph if normalize_name(name) == normalized_requested]
        if len(possible) > 1:
            ambiguous_matches.extend(possible)

    if normalized_requested not in graph:
        status = "not-installed"
    elif normalized_requested in direct_names:
        status = "direct"
    elif direct_names:
        chains, missing_parents, cycles = find_dependency_chains(
            normalized_requested,
            direct_names,
            graph,
        )
        if chains:
            status = "transitive"
        else:
            status = "unknown"
            missing_parents = missing_parents
            cycles = cycles
    else:
        status = "unknown"
        missing_parents = []
        cycles = []

    if status == "unknown":
        if not direct_names:
            warnings.append(
                "no active direct dependencies could be established from project metadata in the current directory"
            )
        if normalized_requested in graph:
            chains, missing_parents, cycles = find_dependency_chains(
                normalized_requested,
                direct_names,
                graph,
            )
        else:
            chains = []
            missing_parents = []
            cycles = []

    elif status == "direct":
        chains, missing_parents, cycles = find_dependency_chains(
            normalized_requested,
            direct_names,
            graph,
        )
    elif status == "transitive":
        chains, missing_parents, cycles = find_dependency_chains(
            normalized_requested,
            direct_names,
            graph,
        )
    elif status == "not-installed":
        chains = []
        missing_parents = []
        cycles = []

    # Add incomplete installed metadata to warnings.
    for name, distribution in graph.items():
        if distribution.metadata_errors:
            for error in distribution.metadata_errors:
                warnings.append(f"{name}: {error}")

    # Detect declared-but-inactive direct dependencies in a concise manner.
    inactive_direct = [declaration.name for declaration in direct_declarations if not declaration.marker_applies]
    if inactive_direct:
        warnings.append("inactive direct-dependency markers: " + ", ".join(sorted(set(inactive_direct))))

    if ambiguous_matches:
        warnings.append("ambiguous normalized package matches: " + ", ".join(sorted(set(ambiguous_matches))))

    if requested is None:
        version = None
    else:
        version = requested.version

    return AnalysisResult(
        requested_name=requested_name,
        normalized_name=normalized_requested,
        installed=requested is not None,
        version=version,
        status=status,
        direct_declarations=direct_declarations,
        chains=chains,
        missing_parents=missing_parents,
        cycles=cycles,
        warnings=sorted(set(warnings)),
        ambiguous_matches=ambiguous_matches,
        evidence=evidence,
        python_executable=python_executable,
        python_version=python_version,
        environment_markers=environment_markers,
    )


# ---------------------------------------------------------------------------
# Human-readable rendering
# ---------------------------------------------------------------------------


def render_human(result: AnalysisResult, show_tree: bool) -> str:
    lines: list[str] = []
    lines.append(f"Package: {result.normalized_name}")

    if result.installed:
        lines.append(f"Installed version: {result.version or 'unknown'}")
    else:
        lines.append("Installed: no")

    status_labels = {
        "direct": "direct dependency",
        "transitive": "transitive dependency",
        "unknown": "unknown relationship",
        "not-installed": "not installed",
    }
    lines.append(f"Status: {status_labels[result.status]}")

    if result.direct_declarations:
        matching = [
            declaration for declaration in result.direct_declarations if declaration.name == result.normalized_name
        ]
        if matching:
            lines.append("Declared direct dependency:")
            for declaration in matching:
                marker = f"; marker: {declaration.marker_text}" if declaration.marker_text else ""
                lines.append(f"  - {declaration.requirement} (source: {declaration.source}{marker})")

    if result.chains:
        lines.append("Dependency chain(s):")
        for chain in result.chains:
            lines.append("  " + " -> ".join(chain))

        if show_tree:
            lines.append("Dependency tree:")
            render_tree(result.normalized_name, result.chains, lines)

    if result.missing_parents:
        lines.append("Missing parent packages: " + ", ".join(result.missing_parents))

    if result.cycles:
        lines.append("Cycles detected:")
        for cycle in result.cycles:
            lines.append("  " + " -> ".join(cycle))

    if result.ambiguous_matches:
        lines.append("Ambiguous normalized matches: " + ", ".join(result.ambiguous_matches))

    if result.warnings:
        lines.append("Uncertainty:")
        for warning in result.warnings:
            lines.append("  - " + warning)

    lines.append(
        f"Evidence: installed environment {result.python_executable}; "
        f"project directory {result.evidence[1].split(': ', 1)[-1]}"
        if len(result.evidence) > 1
        else "Evidence: available package metadata"
    )
    lines.append(f"Environment: Python {result.python_version} ({result.python_executable})")

    return "\n".join(lines)


def render_tree(
    target: str,
    chains: Sequence[Sequence[str]],
    lines: list[str],
) -> None:
    roots: dict[str, dict[str, object]] = {}

    for chain in chains:
        node = roots
        for index, package in enumerate(chain):
            children = node.setdefault(package, {})
            node = children  # type: ignore[assignment]

    def print_node(
        mapping: dict[str, object],
        prefix: str = "",
        is_last: bool = True,
    ) -> None:
        items = list(mapping)
        for index, name in enumerate(items):
            final = index == len(items) - 1
            suffix = "    " if final else " │  "
            marker = "└── " if final else "├── "
            lines.append(prefix + marker + name)
            children = mapping[name]
            if isinstance(children, dict) and children:
                print_node(children, prefix + suffix, final)

    print_node(roots)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="whydep",
        description=(
            "Explain why a Python package appears in an installed environment "
            "using distribution metadata and project declarations."
        ),
    )
    parser.add_argument(
        "package",
        nargs="?",
        help="package name to explain",
    )
    parser.add_argument(
        "--tree",
        action="store_true",
        help="show dependency chains as a tree",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="write stable JSON to stdout",
    )
    parser.add_argument(
        "--python",
        metavar="PATH",
        default=sys.executable,
        help="interpreter whose installed environment should be inspected",
    )
    parser.add_argument(
        "--project",
        metavar="PATH",
        default=".",
        help="project directory containing pyproject.toml or requirements.txt",
    )
    return parser


def resolve_python_executable(value: str) -> str:
    path = Path(value)

    if path.is_absolute():
        return str(path.resolve())

    if os.sep in value or (os.altsep and os.altsep in value):
        return str(path.resolve())

    resolved = shutil_which(value)
    return resolved or value


def shutil_which(value: str) -> str | None:
    import shutil

    return shutil.which(value)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.package is None:
        parser.print_help(sys.stderr)
        return EXIT_USAGE_ERROR

    if args.json and args.tree:
        # Tree and JSON are compatible, but --tree has no JSON rendering effect.
        pass

    try:
        python_executable = resolve_python_executable(args.python)
        environment = get_environment_markers(python_executable)
        python_version = str(environment.get("python_full_version") or environment.get("python_version") or "unknown")

        result = analyze(
            requested_name=args.package,
            python_executable=python_executable,
            python_version=python_version,
            environment_markers=environment,
            project_directory=Path(args.project).resolve(),
        )
    except RuntimeError as exc:
        print(f"whydep: analysis failed: {exc}", file=sys.stderr)
        return EXIT_ANALYSIS_ERROR
    except Exception as exc:
        print(f"whydep: unexpected analysis failure: {exc}", file=sys.stderr)
        return EXIT_ANALYSIS_ERROR

    if args.json:
        print(json.dumps(result.to_dict(), indent=2, sort_keys=True))
    else:
        print(render_human(result, args.tree))

    if not result.installed:
        return EXIT_NOT_INSTALLED
    if result.status == "unknown" and result.warnings:
        return EXIT_OK
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
