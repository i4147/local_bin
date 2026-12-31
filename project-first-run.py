#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: project-first-run.py, a read-only CLI that diagnoses how to
set up an unfamiliar Python repository by inspecting config files, dependencies, services,
migrations, and tests, and printing suggested setup commands it never executes.

PURPOSE & SCOPE
- Implement "project-first-run": scan a repository root and produce (a) a compact diagnostic
  report (blockers, facts, likely setup steps), (b) a JSON dump of everything found, or (c) a
  commented script of suggested commands. The program never runs repository code or shell
  commands; it reads configuration and source files, checks local executable availability via
  shutil.which, imports nothing from the repo, and makes loopback TCP connection checks for
  Compose-declared ports.
- Stdlib only: argparse, ast (syntax validation only), contextlib, fnmatch.translate, json,
  os, pathlib, re, shutil, socket, sys, typing, tomllib (lazy), importlib.machinery (lazy).
  Python 3.11+.

CONSTANTS AND HELPERS (exact signatures)
- SKIP_DIRS: set[str] = {".git", ".hg", ".svn", ".venv", "venv", "env", "__pycache__",
  "node_modules", ".tox", ".mypy_cache", ".pytest_cache", "dist", "build"}.
  MAX_READ_BYTES: int = 1_000_000; MAX_SCAN_FILES: int = 5_000.
  LOCKFILES: dict[str, str] = {"uv.lock": "uv", "poetry.lock": "poetry", "Pipfile.lock":
  "pipenv", "pdm.lock": "pdm", "conda-lock.yml": "conda-lock", "environment.yml": "conda"}.
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path] -
  drop-in Path.glob/rglob replacement built on os.scandir (same wildcard semantics; dotfiles
  matched; no descent into symlinked directories).
- read_text(path: Path) -> str - utf-8 with errors="replace"; empty string when the file is
  unreadable or larger than MAX_READ_BYTES.
- rel(path: Path, root: Path) -> str - posix path relative to root ("." when equal), or the
  absolute string when not relative.
- walk_files(root: Path, *, suffixes: set[str] | None = None) -> Iterator[Path] - os.walk
  with followlinks=False, pruning SKIP_DIRS and dot-directories, visiting names sorted,
  optional case-insensitive suffix filter, and a hard stop after MAX_SCAN_FILES yields.
- parse_toml(path: Path) -> dict[str, Any] - tomllib over read_text; decode errors -> {}.

DISCOVERY FUNCTIONS (exact signatures)
- pyprojects(root: Path) -> list[Path] - all pyproject.toml files found by walk_files, sorted
  by (path depth below root, string).
- requirement_names(root: Path) -> set[str] - from files named requirements*.txt: skip blank
  lines, comments, "-r " and "--requirement " includes; take the leading
  [A-Za-z0-9_.-]+ run, lowercased, with "-" and "." mapped to "_".
- dependency_names(data: dict[str, Any], root: Path) -> set[str] - pyproject [project]
  dependencies and every optional-dependencies group (leading [A-Za-z0-9_.-]+ run of each
  entry, same normalization) plus [tool.poetry] dependencies and dev-dependencies table keys
  (excluding the key "python"), unioned with requirement_names(root).
- env_var_names(root: Path) -> tuple[set[str], set[str]] - example names from KEY= lines in
  .env.example, .env.sample, or env.example at the root; code names from every .py file via
  the two-alternative regex matching (os.)?environ[ 'NAME' ] and (os.)?environ.get('NAME'
  (single or double quotes); Python sources are also ast.parse'd with errors suppressed
  (validation only, never executed). Returns (all names unioned with example names, example
  names only).
- parse_compose(root: Path) -> list[dict[str, Any]] - a conservative line-based parser (no
  YAML dependency) over the first existing of compose.yaml, compose.yml, docker-compose.yaml,
  docker-compose.yml: inside the top-level "services:" section, a line matching
  ^[A-Za-z0-9_.-]+:\s*(?:#.*)?$ starts a service {"name", "image": None, "ports": [],
  "file": compose filename}; "image:" lines set the image (regex image:\s*['\"]?([^'\"#\s]+));
  a list-item line matching -\s*['\"]?(\d+)(?::\d+)?(?:/\w+)?['\"]? records the first number
  as a port, but only when the substring "ports:" occurs in the slice of the current line
  plus up to the four preceding lines (located via the first index of the identical line
  text in the file). One entry per file/service pair.
- service_checks(services: list[dict[str, Any]]) -> list[dict[str, Any]] - for every port:
  AF_INET/SOCK_STREAM socket, settimeout(0.15), connect_ex(("127.0.0.1", int(port))); open is
  connect_ex == 0; OSError/ValueError count as closed. Each service dict gains "checks":
  [{"port", "open"}].
- migration_info(root: Path) -> tuple[str | None, int] - alembic.ini present -> ("alembic
  upgrade head", count of *.py files in alembic/versions); else a manage.py at the root whose
  text contains "django" (case-insensitive) -> ("python manage.py migrate", 0); else a
  migrations/ directory -> (None, recursive file count); else (None, 0).

MAIN ANALYSIS (main_data(root: Path) -> dict[str, Any])
- Python version: first of .python-version / .tool-versions containing a match of
  \b(?:python\s+)?(\d+\.\d+(?:\.\d+)?) -> {"version", "source": filename}.
- Package manager: first lockfile name present at the root (LOCKFILES insertion order) maps
  to its manager; else "pip" when requirements*.txt files exist (sorted by name); else None.
- Tests: pytest_config = pytest.ini or tox.ini exists or [tool.pytest] present; markers from
  tool.pytest.ini_options.markers (a list) plus every ^\s*([A-Za-z0-9_-]+)\s*: key in
  pytest.ini; test_framework is "pytest" when pytest_config or a root-level test/tests
  directory exists, else "unidentified" when any root entry starts with "test_", else "no
  tests found".
- Lint: [tool] table keys ruff, mypy, black (in that order). Pre-commit: .pre-commit-config.yaml
  presence; hook_count = count of ^\s*-\s+repo\s: regex matches (MULTILINE).
- Dependency availability: for each normalized dependency name, importlib.machinery.
  PathFinder.find_spec(module, safe_paths) where module drops any "[extras]" and maps "-" to
  "_" and safe_paths is sys.path resolved minus the repository root itself and any path
  containing it (so the repo is never imported); spec found -> available, else missing
  (ImportError/ValueError/OSError also count as missing).
- venv: .venv directory presence and the number of *.dist-info / *.egg-info entries in the
  first lib/python*/site-packages directory found inside it.
- Binaries: regex \b(docker|uv|poetry|pdm|pipenv|pytest|pre-commit|ruff|mypy|alembic)\b over a
  string assembled from lint tools, manager, docker (when services exist), pytest, pre-commit,
  and alembic mentions; missing_binaries lists those not found by shutil.which.
- Returned dict keys exactly: root, name (project name or directory name), projects (relative
  pyproject paths), python, requires_python, runtime_python (current interpreter
  major.minor.micro), manager, lockfiles, requirements, env, env_example, services (with
  checks), migration, migration_count, test_framework, markers (sorted unique), lint,
  precommit, hook_count, venv, venv_packages, dependencies (sorted), available_dependencies,
  missing_dependencies, missing_binaries.

SETUP STEP INFERENCE (setup_steps(data: dict[str, Any]) -> list[dict[str, str]])
- Install step by manager: uv -> "uv sync" [uv.lock]; poetry -> "poetry install"
  [poetry.lock]; pdm -> "pdm install" [pdm.lock]; pipenv -> "pipenv sync" [Pipfile.lock];
  conda -> "conda env create -f environment.yml" [environment.yml]; conda-lock ->
  "conda-lock install" [conda-lock.yml]; else when requirements exist -> "python -m pip
  install -r {first requirements file}". Each step is {"command", "source"}.
- When env example keys exist: "cp .env.example .env" [.env.example].
- When services exist: "docker compose up -d {service names joined by spaces}" [first compose
  filename, sorted].
- When a migration command exists: prefixed "uv run " when the manager is uv; source
  "alembic.ini" when the command starts with "alembic", else "manage.py".
- When the test framework is pytest: "pytest -q", plus ' -m "not slow"' when "slow" is among
  the markers; source "pyproject.toml" when markers exist, else "pytest.ini" when present,
  else "tests/"; "uv run " prefix under uv.

REPORT (report(data: dict[str, Any]) -> str)
- Blockers (each prefixed in output with two spaces): missing binaries -> the character
  chr(0x2717) followed by " missing tools: " + comma list; missing dependencies -> chr(0x2717)
  + " dependencies not found in current interpreter: " + first 8 names; interpreter mismatch
  (repo-declared version's first two components not a prefix of the running version) ->
  chr(0x2717) + f" interpreter mismatch: repo says {expected}, current is {runtime}"; no
  Python evidence -> "! insufficient evidence to identify the repository Python version";
  multiple pyprojects -> "! multiple pyproject.toml files; root-level setup may not cover the
  whole monorepo". When any blockers exist the report starts with "BLOCKERS" then the items.
- Header: "REPO  {name} ({tags})" where tags (Python version or "Python version unknown",
  manager, test framework unless "no tests found", "docker compose" when services,
  "pre-commit" when configured) are joined with the separator " " + chr(0xB7) + " " (space,
  middle dot, space). Then "FACTS".
- Fact lines (label column then three spaces): "interpreter" (version source/value plus
  requires-python, or requires-python alone, or "insufficient evidence"); "package mgr"
  ("{manager} ({lockfiles or requirements})" plus " " + chr(0x2014) + " not installed " +
  chr(0x26A0) when the manager binary is missing, or "no recognized lockfile or requirements
  file"); "venv" (".venv present, N packages detected" or ".venv not present"); "env"
  (example keys, keys absent from the example, and ".env missing" when the file does not
  exist, or "no environment-variable evidence found"); "services" (per service "name (image;
  ports)" joined by "; " plus " " + chr(0x2014) + " localhost: {port open|closed, ...}" when
  checks exist, or "no supported Compose file found"); "migrations" ("{n} detected " +
  chr(0x2192) + " `{command}`" in backticks, "{n} files found; command unclear", or "no
  recognized migration configuration"); "tests" (framework plus "; markers: ..." and ";
  needs TEST_DATABASE_URL" when that env name was found); "lint"; "hooks" (.pre-commit-config
  details) when configured.
- "LIKELY SETUP (inferred from evidence; review before running)" with numbered steps
  f"  {i}. {command}  [from: {source}]", or "LIKELY SETUP" plus "  insufficient evidence to
  suggest setup commands".
- The final report is capped at the first 25 lines.

SCRIPT OUTPUT (script_output(data: dict[str, Any]) -> str)
- Comment header "# Generated by project-first-run; not verified." and "# Review every command
  before running it. This tool did not run these commands."; "# Insufficient evidence to
  generate setup commands." when no steps; then per step "# from: {source}" and the command;
  trailing newline.

CLI (main() -> int)
- argparse prog "project-first-run", description "Read-only setup diagnosis; never runs
  repository commands or code.". Positional path (nargs="?", default ".", help "repository
  path (default: current directory)"); -j/--json (flag, "emit the report as JSON"); -s/
  --script (flag, "print suggested commands only; never execute them"); a second hidden
  positional doctor (nargs="?", choices ["doctor"], help=argparse.SUPPRESS) accepted for
  legacy invocation and otherwise ignored.
- Root = Path(args.path).expanduser().resolve(); not a directory -> parser.error(f"not a
  directory: {root}"). Behavior: --script prints script_output without a trailing extra
  newline; --json adds "report" and "suggested_steps" keys to the data dict and prints
  json.dumps(data, indent=2, sort_keys=True); default prints report(data). Returns 0.

EDGE CASES & ERROR HANDLING
- Unreadable, oversized, or malformed files degrade to empty data; TOML that fails to parse is
  treated as absent; the tool never raises on bad input.
- The repository is excluded from the module search path before probing dependency
  availability, and no repo code is ever imported or executed.
- Compose parsing is intentionally conservative: unknown YAML constructs are ignored; only
  the four well-known compose filenames at the root are considered.
- Loopback port checks are bounded by a 0.15 s timeout; failures read as closed ports.
- Walks are bounded (MAX_SCAN_FILES) and skip VCS/cache/vendor directories and dot-dirs.

NON-FUNCTIONAL
- Strictly read-only with respect to the repository (no writes, no subprocesses, no imports
  of repo code); the only network activity is the loopback connect checks.
- Deterministic output (sorted listings and steps; report capped at 25 lines).
- Works on Linux and Termux/Android (env python shebang), Python 3.11+."""

from __future__ import annotations
import argparse
import ast
import contextlib
from fnmatch import translate
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sys
from typing import TYPE_CHECKING, Any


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


SKIP_DIRS: set[str] = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    "node_modules",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    "dist",
    "build",
}
MAX_READ_BYTES: int = 1_000_000
MAX_SCAN_FILES: int = 5_000

LOCKFILES: dict[str, str] = {
    "uv.lock": "uv",
    "poetry.lock": "poetry",
    "Pipfile.lock": "pipenv",
    "pdm.lock": "pdm",
    "conda-lock.yml": "conda-lock",
    "environment.yml": "conda",
}


def read_text(path: Path) -> str:
    """Read a small text/config file; return empty text for unreadable files."""
    try:
        if path.stat().st_size > MAX_READ_BYTES:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return ""


def rel(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix() or "."
    except ValueError:
        return str(path)


def walk_files(root: Path, *, suffixes: set[str] | None = None):
    count = 0
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        base = Path(current)
        for name in sorted(files):
            path = base / name
            if suffixes is None or path.suffix.lower() in suffixes:
                yield path
                count += 1
                if count >= MAX_SCAN_FILES:
                    return


def parse_toml(path: Path) -> dict[str, Any]:
    import tomllib

    try:
        return tomllib.loads(read_text(path))
    except (tomllib.TOMLDecodeError, ValueError):
        return {}


def pyprojects(root: Path) -> list[Path]:
    found = [p for p in walk_files(root) if p.name == "pyproject.toml"]
    return sorted(found, key=lambda p: (len(p.relative_to(root).parts), str(p)))


def requirement_names(root: Path) -> set[str]:
    names: set[str] = set()
    for path in walk_files(root):
        if not (path.name.startswith("requirements") and path.suffix == ".txt"):
            continue
        for line in read_text(path).splitlines():
            line = line.strip()
            if not line or line.startswith(("#", "-r ", "--requirement ")):
                continue
            match = re.match(r"[A-Za-z0-9_.-]+", line)
            if match:
                names.add(match.group(0).lower().replace("-", "_").replace(".", "_"))
    return names


def dependency_names(data: dict[str, Any], root: Path) -> set[str]:
    names: set[str] = set()
    project = data.get("project", {})
    for item in project.get("dependencies", []) if isinstance(project, dict) else []:
        match = re.match(r"\s*([A-Za-z0-9_.-]+)", str(item))
        if match:
            names.add(match.group(1).lower().replace("-", "_").replace(".", "_"))

    optional = project.get("optional-dependencies", {}) if isinstance(project, dict) else {}
    if isinstance(optional, dict):
        for group in optional.values():
            if isinstance(group, list):
                for item in group:
                    match = re.match(r"\s*([A-Za-z0-9_.-]+)", str(item))
                    if match:
                        names.add(match.group(1).lower().replace("-", "_").replace(".", "_"))

    poetry = data.get("tool", {}).get("poetry", {})
    if isinstance(poetry, dict):
        for section in ("dependencies", "dev-dependencies"):
            deps = poetry.get(section, {})
            if isinstance(deps, dict):
                names.update(
                    str(name).lower().replace("-", "_").replace(".", "_") for name in deps if name.lower() != "python"
                )
    return names | requirement_names(root)


def env_var_names(root: Path) -> tuple[set[str], set[str]]:
    """Return discovered environment names and names from an example file."""
    found: set[str] = set()
    example_names: set[str] = set()
    for candidate in (".env.example", ".env.sample", "env.example"):
        path = root / candidate
        if path.is_file():
            for line in read_text(path).splitlines():
                match = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
                if match:
                    example_names.add(match.group(1))

    env_pattern = re.compile(
        r"""(?:os\.)?environ\s*(?:\[\s*['"]([A-Za-z_][A-Za-z0-9_]*)['"]\s*\])"""
        r"""|(?:os\.)?environ\.get\(\s*['"]([A-Za-z_][A-Za-z0-9_]*)['"]"""
    )
    for path in walk_files(root, suffixes={".py"}):
        source = read_text(path)
        # AST parsing is used only to validate Python syntax; no code is executed.
        with contextlib.suppress(SyntaxError, ValueError):
            ast.parse(source, filename=str(path))
        for match in env_pattern.finditer(source):
            found.update(group for group in match.groups() if group)
    return found | example_names, example_names


def parse_compose(root: Path) -> list[dict[str, Any]]:
    """Extract a conservative service/image/port summary without a YAML dependency."""
    compose_files = [
        p
        for p in (
            root / "compose.yaml",
            root / "compose.yml",
            root / "docker-compose.yaml",
            root / "docker-compose.yml",
        )
        if p.is_file()
    ]
    services: list[dict[str, Any]] = []
    for path in compose_files:
        text = read_text(path)
        lines = text.splitlines()
        in_services = False
        service: dict[str, Any] | None = None
        section_indent = 0
        service_indent = 0

        for line in lines:
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            indent = len(line) - len(line.lstrip())
            stripped = line.strip()
            if indent == 0:
                in_services = stripped == "services:"
                service = None
                continue
            if not in_services:
                continue
            if re.match(r"^[A-Za-z0-9_.-]+:\s*(?:#.*)?$", stripped):
                service_indent = indent
                name = stripped.split(":", 1)[0]
                service = {"name": name, "image": None, "ports": [], "file": path.name}
                services.append(service)
                section_indent = indent
                continue
            if service is None or indent <= section_indent:
                continue
            image_match = re.match(r"image:\s*['\"]?([^'\"#\s]+)", stripped)
            if image_match:
                service["image"] = image_match.group(1)
            port_match = re.match(r"-\s*['\"]?(\d+)(?::\d+)?(?:/\w+)?['\"]?", stripped)
            if port_match and "ports:" in "\n".join(lines[max(0, lines.index(line) - 4) : lines.index(line) + 1]):
                service["ports"].append(port_match.group(1))
    # Keep one entry per file/service pair.
    return services


def service_checks(services: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results = []
    for service in services:
        states = []
        for port in service["ports"]:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                    sock.settimeout(0.15)
                    status = sock.connect_ex(("127.0.0.1", int(port)))
                states.append({"port": port, "open": status == 0})
            except (OSError, ValueError):
                states.append({"port": port, "open": False})
        results.append({**service, "checks": states})
    return results


def migration_info(root: Path) -> tuple[str | None, int]:
    if (root / "alembic.ini").is_file():
        versions = root / "alembic" / "versions"
        count = sum(1 for p in _scandir_glob(versions, "*.py")) if versions.is_dir() else 0
        return "alembic upgrade head", count
    for name in ("manage.py",):
        if (root / name).is_file() and "django" in read_text(root / name).lower():
            return "python manage.py migrate", 0
    if (root / "migrations").is_dir():
        return None, sum(1 for p in _scandir_glob(root / "migrations", "*", recursive=True) if p.is_file())
    return None, 0


def main_data(root: Path) -> dict[str, Any]:
    import importlib.machinery

    projects = pyprojects(root)
    root_project = root / "pyproject.toml"
    data = parse_toml(root_project) if root_project.is_file() else {}
    project_meta = data.get("project", {}) if isinstance(data, dict) else {}
    name = project_meta.get("name") if isinstance(project_meta, dict) else None

    python_version = None
    for filename in (".python-version", ".tool-versions"):
        text = read_text(root / filename).strip()
        if text:
            match = re.search(r"\b(?:python\s+)?(\d+\.\d+(?:\.\d+)?)", text)
            if match:
                python_version = {"version": match.group(1), "source": filename}
                break

    requires_python = project_meta.get("requires-python") if isinstance(project_meta, dict) else None
    lockfiles = [name for name in LOCKFILES if (root / name).is_file()]
    requirements = sorted(p.name for p in _scandir_glob(root, "requirements*.txt") if p.is_file())
    manager = LOCKFILES[lockfiles[0]] if lockfiles else ("pip" if requirements else None)

    tools = data.get("tool", {}) if isinstance(data, dict) else {}
    pytest_config = (root / "pytest.ini").is_file() or (root / "tox.ini").is_file()
    pytest_config |= isinstance(tools, dict) and "pytest" in tools
    markers: list[str] = []
    if isinstance(tools, dict):
        markers = tools.get("pytest", {}).get("ini_options", {}).get("markers", []) or []
    if (root / "pytest.ini").is_file():
        markers += re.findall(r"^\s*([A-Za-z0-9_-]+)\s*:", read_text(root / "pytest.ini"), re.MULTILINE)
    tests_exist = any(p.is_dir() and p.name in {"test", "tests"} for p in root.iterdir())
    test_framework = (
        "pytest"
        if pytest_config or tests_exist
        else ("unidentified" if any(p.name.startswith("test_") for p in root.iterdir()) else "no tests found")
    )

    lint_tools = []
    if isinstance(tools, dict):
        if "ruff" in tools:
            lint_tools.append("ruff")
        if "mypy" in tools:
            lint_tools.append("mypy")
        if "black" in tools:
            lint_tools.append("black")
    precommit = root / ".pre-commit-config.yaml"
    hook_count = len(re.findall(r"^\s*-\s+repo\s*:", read_text(precommit), re.MULTILINE)) if precommit.is_file() else 0

    env_names, example_names = env_var_names(root)
    services = service_checks(parse_compose(root))
    migration, migration_count = migration_info(root)

    deps = sorted(dependency_names(data, root))
    # Search installed module specs without adding the repo to the search path.
    root_resolved = root.resolve()
    safe_paths = []
    for item in sys.path:
        try:
            resolved = Path(item or os.getcwd()).resolve()
            if resolved != root_resolved and root_resolved not in resolved.parents:
                safe_paths.append(str(resolved))
        except (OSError, RuntimeError):
            continue
    available = []
    missing = []
    for package in deps:
        module = package.split("[", 1)[0].replace("-", "_")
        try:
            spec = importlib.machinery.PathFinder.find_spec(module, safe_paths)
            (available if spec else missing).append(package)
        except (ImportError, ValueError, OSError):
            missing.append(package)

    venv_path = root / ".venv"
    venv_packages = 0
    if venv_path.is_dir():
        for site in _scandir_glob(venv_path, "lib/python*/site-packages"):
            venv_packages = sum(1 for p in site.iterdir() if p.name.endswith((".dist-info", ".egg-info")))
            break

    binaries = sorted(
        set(
            re.findall(
                r"\b(?:docker|uv|poetry|pdm|pipenv|pytest|pre-commit|ruff|mypy|alembic)\b",
                " ".join(lint_tools)
                + " "
                + str(manager or "")
                + " "
                + ("docker" if services else "")
                + (" pytest" if test_framework == "pytest" else "")
                + (" pre-commit" if precommit.is_file() else "")
                + (" alembic" if migration else ""),
            )
        )
    )
    missing_bins = [binary for binary in binaries if shutil.which(binary) is None]

    return {
        "root": str(root),
        "name": name or root.name,
        "projects": [rel(p, root) for p in projects],
        "python": python_version,
        "requires_python": requires_python,
        "runtime_python": ".".join(map(str, sys.version_info[:3])),
        "manager": manager,
        "lockfiles": lockfiles,
        "requirements": requirements,
        "env": sorted(env_names),
        "env_example": sorted(example_names),
        "services": services,
        "migration": migration,
        "migration_count": migration_count,
        "test_framework": test_framework,
        "markers": sorted(set(markers)),
        "lint": lint_tools,
        "precommit": precommit.is_file(),
        "hook_count": hook_count,
        "venv": venv_path.is_dir(),
        "venv_packages": venv_packages,
        "dependencies": deps,
        "available_dependencies": available,
        "missing_dependencies": missing,
        "missing_binaries": missing_bins,
    }


def setup_steps(data: dict[str, Any]) -> list[dict[str, str]]:
    steps: list[dict[str, str]] = []
    manager = data["manager"]
    lockfiles = data["lockfiles"]
    requirements = data["requirements"]

    install_commands = {
        "uv": ("uv sync", "uv.lock"),
        "poetry": ("poetry install", "poetry.lock"),
        "pdm": ("pdm install", "pdm.lock"),
        "pipenv": ("pipenv sync", "Pipfile.lock"),
        "conda": ("conda env create -f environment.yml", "environment.yml"),
        "conda-lock": ("conda-lock install", "conda-lock.yml"),
    }
    if manager in install_commands:
        command, source = install_commands[manager]
        steps.append({"command": command, "source": source})
    elif requirements:
        steps.append({"command": f"python -m pip install -r {requirements[0]}", "source": requirements[0]})

    if data["root"] and data["env_example"]:
        steps.append({"command": "cp .env.example .env", "source": ".env.example"})

    compose_names = [s["name"] for s in data["services"]]
    if compose_names:
        compose_files = sorted({s["file"] for s in data["services"]})
        steps.append({"command": "docker compose up -d " + " ".join(compose_names), "source": compose_files[0]})

    if data["migration"]:
        source = "alembic.ini" if data["migration"].startswith("alembic") else "manage.py"
        prefix = "uv run " if manager == "uv" else ""
        steps.append({"command": prefix + data["migration"], "source": source})

    if data["test_framework"] == "pytest":
        command = "pytest -q"
        if data["markers"]:
            command += ' -m "not slow"' if "slow" in data["markers"] else ""
        source = (
            "pyproject.toml"
            if data["markers"]
            else ("pytest.ini" if Path(data["root"], "pytest.ini").is_file() else "tests/")
        )
        if manager == "uv":
            command = "uv run " + command
        steps.append({"command": command, "source": source})

    return steps


def report(data: dict[str, Any]) -> str:
    blockers = []
    if data["missing_binaries"]:
        blockers.append("✗ missing tools: " + ", ".join(data["missing_binaries"]))
    if data["missing_dependencies"]:
        blockers.append(
            "✗ dependencies not found in current interpreter: " + ", ".join(data["missing_dependencies"][:8])
        )
    if data["python"]:
        expected = data["python"]["version"]
        current = ".".join(data["runtime_python"].split(".")[:2])
        if not expected.startswith(current):
            blockers.append(f"✗ interpreter mismatch: repo says {expected}, current is {data['runtime_python']}")
    else:
        blockers.append("! insufficient evidence to identify the repository Python version")
    if len(data["projects"]) > 1:
        blockers.append("! multiple pyproject.toml files; root-level setup may not cover the whole monorepo")

    lines = []
    if blockers:
        lines.extend(["BLOCKERS", *[f"  {item}" for item in blockers]])
    tags = [f"Python {data['python']['version']}" if data["python"] else "Python version unknown"]
    tags += [data["manager"]] if data["manager"] else []
    tags += [data["test_framework"]] if data["test_framework"] != "no tests found" else []
    if data["services"]:
        tags.append("docker compose")
    if data["precommit"]:
        tags.append("pre-commit")
    lines.append(f"REPO  {data['name']} ({' · '.join(tags)})")
    lines.append("FACTS")

    if data["python"]:
        value = f"{data['python']['source']} = {data['python']['version']}"
        if data["requires_python"]:
            value += f" ; pyproject requires-python {data['requires_python']}"
        lines.append(f"  interpreter   {value}")
    elif data["requires_python"]:
        lines.append(f"  interpreter   pyproject requires-python {data['requires_python']}")
    else:
        lines.append("  interpreter   insufficient evidence")

    if data["manager"]:
        files = ", ".join(data["lockfiles"] or data["requirements"])
        detail = f"{data['manager']} ({files})"
        if data["manager"] in data["missing_binaries"]:
            detail += " — not installed ⚠"
        lines.append(f"  package mgr   {detail}")
    else:
        lines.append("  package mgr   no recognized lockfile or requirements file")

    if data["venv"]:
        detail = f".venv present, {data['venv_packages']} packages detected"
    else:
        detail = ".venv not present"
    lines.append(f"  venv          {detail}")

    if data["env"]:
        missing_env = sorted(set(data["env"]) - set(data["env_example"]))
        detail = ".env.example keys: " + ", ".join(data["env_example"] or ["none"])
        if missing_env:
            detail += "; absent from example: " + ", ".join(missing_env)
        if not (Path(data["root"]) / ".env").exists():
            detail += "; .env missing"
        lines.append(f"  env           {detail}")
    else:
        lines.append("  env           no environment-variable evidence found")

    if data["services"]:
        descriptions = []
        for service in data["services"]:
            image = service["image"] or "image unspecified"
            ports = ",".join(service["ports"]) or "no mapped ports"
            descriptions.append(f"{service['name']} ({image}; {ports})")
        states = [f"{c['port']} {'open' if c['open'] else 'closed'}" for s in data["services"] for c in s["checks"]]
        lines.append(
            "  services      " + "; ".join(descriptions) + (f" — localhost: {', '.join(states)}" if states else "")
        )
    else:
        lines.append("  services      no supported Compose file found")

    if data["migration"]:
        lines.append(f"  migrations    {data['migration_count']} detected → `{data['migration']}`")
    elif data["migration_count"]:
        lines.append(f"  migrations    {data['migration_count']} files found; command unclear")
    else:
        lines.append("  migrations    no recognized migration configuration")

    tests = data["test_framework"]
    if data["markers"]:
        tests += "; markers: " + ", ".join(data["markers"])
    if "TEST_DATABASE_URL" in data["env"]:
        tests += "; needs TEST_DATABASE_URL"
    lines.append(f"  tests         {tests}")
    lines.append(f"  lint          {', '.join(data['lint']) if data['lint'] else 'no recognized config'}")
    if data["precommit"]:
        lines.append(f"  hooks         .pre-commit-config.yaml: {data['hook_count']} hook repositories")

    steps = setup_steps(data)
    if steps:
        lines.append("LIKELY SETUP (inferred from evidence; review before running)")
        lines.extend(f"  {i}. {item['command']}  [from: {item['source']}]" for i, item in enumerate(steps, start=1))
    else:
        lines.append("LIKELY SETUP")
        lines.append("  insufficient evidence to suggest setup commands")

    # Keep reports compact while preserving blockers and the key diagnosis.
    return "\n".join(lines[:25])


def script_output(data: dict[str, Any]) -> str:
    lines = [
        "# Generated by project-first-run; not verified.",
        "# Review every command before running it. This tool did not run these commands.",
    ]
    steps = setup_steps(data)
    if not steps:
        lines.append("# Insufficient evidence to generate setup commands.")
    for item in steps:
        lines.append(f"# from: {item['source']}")
        lines.append(item["command"])
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="project-first-run", description="Read-only setup diagnosis; never runs repository commands or code."
    )
    parser.add_argument("path", nargs="?", default=".", help="repository path (default: current directory)")
    parser.add_argument("-j", "--json", action="store_true", help="emit the report as JSON")
    parser.add_argument("-s", "--script", action="store_true", help="print suggested commands only; never execute them")
    parser.add_argument("doctor", nargs="?", choices=["doctor"], help=argparse.SUPPRESS)
    args = parser.parse_args()

    root = Path(args.path).expanduser().resolve()
    if not root.is_dir():
        parser.error(f"not a directory: {root}")

    data = main_data(root)
    if args.script:
        print(script_output(data), end="")
    elif args.json:
        data["report"] = report(data)
        data["suggested_steps"] = setup_steps(data)
        print(json.dumps(data, indent=2, sort_keys=True))
    else:
        print(report(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
