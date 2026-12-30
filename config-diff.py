#!/data/data/com.termux/files/usr/bin/env python

"""
Compare behavior-relevant configuration between machine snapshots.

Standard-library only.
Shell rc files are inspected, never executed.
Snapshot files contain redacted values; review them before sharing.

"""

from __future__ import annotations
import argparse
import configparser
from datetime import datetime, timezone
from fnmatch import translate
import json
import os
from pathlib import Path
import re
import shlex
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


SNAPSHOT_VERSION: int = 1
EFFECTS_VERSION: str = "v1"
MAX_REPORT_LINES: int = 30
MAX_GIT_INCLUDE_DEPTH: int = 10

# Curated, deliberately conservative starter catalog. Extend and review this
# table as product knowledge grows; unknown keys are never assigned guessed effects.
EFFECTS: dict[str, tuple[str, str]] = {
    "user.signingkey": ("behavioral", "Commits may be signed with a different key; signature checks can fail."),
    "commit.gpgsign": ("behavioral", "Commits may be signed on one machine but not the other."),
    "core.autocrlf": ("behavioral", "Git may convert line endings differently, causing checkout or diff churn."),
    "pull.rebase": ("behavioral", "Pulls may rebase on one machine and merge on the other."),
    "init.defaultbranch": ("behavioral", "New repositories may use different initial branch names."),
    "core.editor": ("behavioral", "Git may launch a different editor."),
    "index-url": ("behavioral", "Packages may resolve from different Python package indexes."),
    "extra-index-url": ("behavioral", "Package lookup may include a different Python package index."),
    "addopts": ("behavioral", "Pytest may enable different options, plugins, or marker validation."),
    "pythonhashseed": ("behavioral", "Hash randomization differs; ordering-dependent bugs may be masked or exposed."),
    "pythonpath": ("behavioral", "Python may import modules from different paths."),
    "tz": ("behavioral", "Programs may observe different local time zones."),
    "lang": ("behavioral", "Programs may use different locale and character encoding behavior."),
    "lc_all": ("behavioral", "Programs may use different locale and character encoding behavior."),
    "no_color": ("cosmetic", "Colorized output may be disabled."),
    "http_proxy": ("behavioral", "HTTP requests may use a different proxy."),
    "https_proxy": ("behavioral", "HTTPS requests may use a different proxy."),
    "all_proxy": ("behavioral", "Network requests may use a different proxy."),
    "no_proxy": ("behavioral", "A different set of hosts may bypass the proxy."),
    "ruff.line-length": ("behavioral", "Ruff may report different lint or format results."),
    "ruff.target-version": ("behavioral", "Ruff may apply different Python syntax rules."),
    "mypy.python_version": ("behavioral", "Mypy may check against a different Python version."),
    "black.line-length": ("behavioral", "Black may format code differently."),
    "docker.context": ("behavioral", "Docker commands may target a different context."),
    "docker.currentcontext": ("behavioral", "Docker commands may target a different context."),
}

SECRET_KEY_RE = re.compile(
    r"(password|passwd|token|secret|api[_-]?key|private[_-]?key|" r"credential|authorization|access[_-]?key)",
    re.IGNORECASE,
)
SECRET_VALUE_RE = re.compile(
    r"(?i)(https?://[^/\s:@]+:[^@\s/]+@|"
    r"\b(?:gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{12,}|"
    r"AKIA[0-9A-Z]{16})\b)"
)
ENV_KEYS: set[str] = {
    "PYTHONHASHSEED",
    "PYTHONPATH",
    "PYTHONHOME",
    "TZ",
    "LANG",
    "LC_ALL",
    "NO_COLOR",
    "PIP_INDEX_URL",
    "PIP_EXTRA_INDEX_URL",
    "PIP_CONFIG_FILE",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_SYSTEM",
    "GIT_SSH",
    "GIT_SSL_NO_VERIFY",
}


def redact(key: str, value: Any) -> Any:
    """Replace secret-looking values with a presence marker."""
    if value is None:
        return None
    text = str(value)
    if SECRET_KEY_RE.search(key) or SECRET_VALUE_RE.search(text):
        return "SET (redacted)"
    return text


def safe_read(path: Path) -> str:
    try:
        # newline="" preserves CRLF for config parsers that care about it.
        with path.open("r", encoding="utf-8", errors="replace", newline="") as f:
            return f.read()
    except (OSError, UnicodeError):
        return ""


def flatten(value: Any, prefix: str = "") -> dict[str, str]:
    result: dict[str, str] = {}
    if isinstance(value, dict):
        for key, child in value.items():
            name = f"{prefix}.{key}" if prefix else str(key)
            result.update(flatten(child, name))
    elif isinstance(value, list):
        result[prefix] = json.dumps(value, ensure_ascii=False, sort_keys=True)
    else:
        result[prefix] = str(value)
    return result


def toml_values(path: Path, selector: tuple[str, ...] | None = None) -> dict[str, str]:
    import tomllib

    try:
        parsed = tomllib.loads(safe_read(path))
    except (tomllib.TOMLDecodeError, OSError):
        return {}
    if selector:
        for part in selector:
            if not isinstance(parsed, dict) or part not in parsed:
                return {}
            parsed = parsed[part]
    return flatten(parsed)


def ini_values(path: Path) -> dict[str, str]:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str.lower
    try:
        parser.read_string(safe_read(path))
    except configparser.Error:
        return {}
    result: dict[str, str] = {}
    for key, value in parser.defaults().items():
        result[key] = value.strip()
    for section in parser.sections():
        for key, value in parser.items(section, raw=True):
            result[f"{section}.{key}"] = value.strip()
    return result


def json_values(path: Path) -> dict[str, str]:
    try:
        parsed = json.loads(safe_read(path))
    except (json.JSONDecodeError, OSError):
        return {}
    return flatten(parsed) if isinstance(parsed, dict) else {}


def ssh_values(path: Path) -> dict[str, str]:
    """Parse simple OpenSSH directives without following or executing anything."""
    result: dict[str, str] = {}
    host = "default"
    for line in safe_read(path).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        try:
            parts = shlex.split(stripped, comments=True)
        except ValueError:
            continue
        if not parts:
            continue
        directive, *args = parts
        if directive.lower() == "host":
            host = " ".join(args) or "default"
        elif args:
            result[f"{host}.{directive.lower()}"] = " ".join(args)
    return result


def shell_values(path: Path) -> dict[str, str]:
    """Read only simple export / set -x assignments; never source the shell file."""
    result: dict[str, str] = {}
    for line in safe_read(path).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = re.match(r"^export\s+([A-Za-z_][A-Za-z0-9_]*)=(.*)$", stripped)
        if match:
            name, value = match.groups()
        else:
            match = re.match(r"^set\s+-x\s+([A-Za-z_][A-Za-z0-9_]*)\s+(.*)$", stripped)
            if not match:
                continue
            name, value = match.groups()
        value = value.strip()
        if value.startswith(("'", '"')) and len(value) >= 2 and value[-1] == value[0]:
            value = value[1:-1]
        # Do not pretend to evaluate shell substitutions or variable expansion.
        if "$(" in value or "${" in value or "`" in value:
            value = "conditional, unknown"
        result[name] = value
    return result


def project_root(args: argparse.Namespace) -> Path:
    return Path(args.repo).expanduser().resolve() if args.repo else Path.cwd().resolve()


def xdg_config(home: Path) -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", home / ".config"))


def source(
    path: Path, label: str, parser: str, *, selector: tuple[str, ...] | None = None, active: bool = True
) -> dict[str, Any]:
    exists = path.is_file()
    values: dict[str, str] = {}
    if exists:
        if parser == "toml":
            values = toml_values(path, selector)
        elif parser == "ini":
            values = ini_values(path)
        elif parser == "json":
            values = json_values(path)
        elif parser == "ssh":
            values = ssh_values(path)
        elif parser == "shell":
            values = shell_values(path)
        elif parser == "environment":
            values = environment_file_values(path)
    return {
        "label": label,
        "exists": exists,
        "mode": (path.stat().st_mode & 0o777) if exists else None,
        "active": active,
        "values": {k: redact(k, v) for k, v in values.items()},
    }


def environment_file_values(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in safe_read(path).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("\"'")
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            result[key] = value
    return result


def git_effective(home: Path, repo: Path) -> dict[str, str]:
    """Ask Git itself to resolve config and include/includeIf rules."""
    import subprocess

    env = os.environ.copy()
    env["HOME"] = str(home)
    env["XDG_CONFIG_HOME"] = str(xdg_config(home))
    env["GIT_CONFIG_NOSYSTEM"] = env.get("GIT_CONFIG_NOSYSTEM", "0")
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "config", "--null", "--list"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=5,
        )
        if proc.returncode:
            return {}
        chunks = proc.stdout.decode("utf-8", "replace").split("\0")
        result: dict[str, str] = {}
        # Git's --null --list emits key\nvalue NUL records.
        for item in chunks:
            if not item:
                continue
            key, sep, value = item.partition("\n")
            if sep:
                result[key.lower()] = redact(key, value)
        return result
    except (OSError, subprocess.TimeoutExpired):
        return {}


def git_sources(home: Path, repo: Path) -> list[dict[str, Any]]:
    # These are informative source-presence entries; effective values come from Git.
    paths = [
        (Path("/etc/gitconfig"), "system"),
        (home / ".gitconfig", "global"),
        (xdg_config(home) / "git" / "config", "global"),
        (repo / ".git" / "config", "repo"),
    ]
    entries = []
    for path, label in paths:
        entries.append({
            "label": label,
            "exists": path.is_file(),
            "mode": (path.stat().st_mode & 0o777) if path.is_file() else None,
            "active": True,
            "values": {},
        })
    entries.append({
        "label": "effective (Git include/includeIf resolution)",
        "exists": True,
        "mode": None,
        "active": True,
        "values": git_effective(home, repo),
    })
    return entries


def capture_tool_sources(tool: str, home: Path, repo: Path) -> list[dict[str, Any]]:
    cfg = xdg_config(home)
    pyproject = repo / "pyproject.toml"

    if tool == "git":
        return git_sources(home, repo)
    if tool == "uv":
        return [
            source(cfg / "uv" / "uv.toml", "user", "toml"),
            source(pyproject, "project", "toml", selector=("tool", "uv")),
        ]
    if tool == "ruff":
        return [
            source(cfg / "ruff" / "ruff.toml", "user", "toml"),
            source(home / ".config" / "ruff.toml", "user", "toml"),
            source(pyproject, "project", "toml", selector=("tool", "ruff")),
        ]
    if tool == "pytest":
        return [
            source(home / ".pytest.ini", "user", "ini"),
            source(cfg / "pytest" / "pytest.ini", "user", "ini"),
            source(repo / "pytest.ini", "project", "ini"),
            source(pyproject, "project", "toml", selector=("tool", "pytest", "ini_options")),
            source(repo / "tox.ini", "project", "ini"),
        ]
    if tool == "pip":
        return [
            source(Path("/etc/pip.conf"), "system", "ini"),
            source(home / ".pip" / "pip.conf", "user", "ini"),
            source(cfg / "pip" / "pip.conf", "user", "ini"),
        ]
    if tool == "poetry":
        return [
            source(cfg / "pypoetry" / "config.toml", "user", "toml"),
            source(pyproject, "project", "toml", selector=("tool", "poetry")),
        ]
    if tool == "mypy":
        return [
            source(home / ".mypy.ini", "user", "ini"),
            source(home / "mypy.ini", "user", "ini"),
            source(repo / "mypy.ini", "project", "ini"),
            source(pyproject, "project", "toml", selector=("tool", "mypy")),
        ]
    if tool == "black":
        return [
            source(cfg / "black" / "black.toml", "user", "toml"),
            source(pyproject, "project", "toml", selector=("tool", "black")),
        ]
    if tool == "coverage":
        return [
            source(home / ".coveragerc", "user", "ini"),
            source(repo / ".coveragerc", "project", "ini"),
            source(pyproject, "project", "toml", selector=("tool", "coverage")),
        ]
    if tool == "docker":
        return [
            source(cfg / "docker" / "config.json", "user", "json"),
            source(Path("/etc/docker/daemon.json"), "system", "json"),
        ]
    if tool == "ssh":
        return [source(Path("/etc/ssh/ssh_config"), "system", "ssh"), source(home / ".ssh" / "config", "user", "ssh")]
    if tool == "shell":
        return [
            source(home / ".bashrc", "user", "shell"),
            source(home / ".zshrc", "user", "shell"),
            source(home / ".config" / "fish" / "config.fish", "user", "shell"),
            source(Path("/etc/environment"), "system", "environment"),
        ]
    if tool == "editor":
        # Conservative settings-only extraction from Vim files.
        result = []
        for path, label in [(home / ".vimrc", "user"), (home / ".config" / "nvim" / "init.lua", "user")]:
            entry = source(path, label, "none")
            if path.is_file():
                values: dict[str, str] = {}
                for line in safe_read(path).splitlines():
                    m = re.match(r"^\s*(?:set\s+|vim\.opt\.)([A-Za-z0-9_.]+)\s*(?:=\s*(.*))?$", line)
                    if m:
                        values[m.group(1)] = redact(m.group(1), m.group(2) or "enabled")
                entry["values"] = values
            result.append(entry)
        return result
    if tool == "systemd":
        enabled = home / ".config" / "systemd" / "user" / "default.target.wants"
        values = {}
        if enabled.is_dir():
            for item in sorted(enabled.iterdir()):
                if item.is_symlink() or item.is_file():
                    values[item.name] = "enabled"
        return [
            {"label": "user enabled units", "exists": enabled.exists(), "mode": None, "active": True, "values": values}
        ]
    return []


def capture(args: argparse.Namespace) -> dict[str, Any]:
    home = Path(args.home).expanduser().resolve() if args.home else Path.home().resolve()
    repo = project_root(args)
    tools = (
        args.tool.split(",")
        if args.tool
        else [
            "git",
            "uv",
            "pytest",
            "ruff",
            "pip",
            "poetry",
            "mypy",
            "black",
            "coverage",
            "docker",
            "ssh",
            "shell",
            "editor",
            "systemd",
        ]
    )
    tools = [t.strip().lower() for t in tools if t.strip()]
    tool_data = {name: capture_tool_sources(name, home, repo) for name in tools}

    env_values = {k: redact(k, os.environ[k]) for k in sorted(ENV_KEYS) if k in os.environ}
    # Include assignments found in shell startup files, but never execute them.
    shell_assignments: dict[str, str] = {}
    for entry in tool_data.get("shell", []):
        if entry["label"] == "user":
            shell_assignments.update(entry["values"])
    env_values.update({k: redact(k, v) for k, v in shell_assignments.items() if k in ENV_KEYS})

    # SSH private-key contents are deliberately never read; compare presence and mode.
    ssh_keys = []
    ssh_dir = home / ".ssh"
    if ssh_dir.is_dir():
        for path in sorted(_scandir_glob(ssh_dir, "id_*")):
            if path.is_file() and not path.name.endswith((".pub", ".known_hosts")):
                ssh_keys.append({"name": path.name, "exists": True, "mode": path.stat().st_mode & 0o777})

    return {
        "snapshot_version": SNAPSHOT_VERSION,
        "effects_version": EFFECTS_VERSION,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "host": socket.gethostname(),
        "tools": tool_data,
        "environment": env_values,
        "ssh_keys": ssh_keys,
    }


def effective_values(sources: list[dict[str, Any]]) -> dict[str, str]:
    """Later sources override earlier ones; project sources are ordered last."""
    result: dict[str, str] = {}
    for entry in sources:
        if entry.get("active", True):
            result.update(entry.get("values", {}))
    return result


def normalize_key(key: str) -> str:
    return key.lower().replace("_", "-")


def effect_for(key: str) -> tuple[str, str]:
    normalized = normalize_key(key)
    # Match exact catalog keys, then common suffixes (e.g. user.addopts).
    if normalized in EFFECTS:
        return EFFECTS[normalized]
    for known, info in EFFECTS.items():
        if normalized.endswith("." + known):
            return info
    return "behavioral", "Effect unknown; review this configuration difference."


def display_value(value: str | None) -> str:
    if value is None:
        return "absent"
    return json.dumps(value, ensure_ascii=False)


def compare_snapshots(a: dict[str, Any], b: dict[str, Any], selected: list[str] | None) -> list[str]:
    lines: list[tuple[int, str]] = []
    tools_a = a.get("tools", {})
    tools_b = b.get("tools", {})
    names = selected or sorted(set(tools_a) | set(tools_b))

    for tool in names:
        sa, sb = tools_a.get(tool, []), tools_b.get(tool, [])
        va, vb = effective_values(sa), effective_values(sb)
        tool_diffs = []
        for key in sorted(set(va) | set(vb)):
            av, bv = va.get(key), vb.get(key)
            if av == bv:
                continue
            severity, effect = effect_for(key)
            title = f"  DIFFERS   {key}    {display_value(av)} → {display_value(bv)}"
            tool_diffs.append((0 if severity == "behavioral" else 1, title))
            tool_diffs.append((2, f"            effect: {effect} [{severity}]"))
        if tool_diffs:
            lines.append((0, tool.upper()))
            lines.extend(tool_diffs)

        # Report shadowed user configs as informational, not effective differences.
        if tool in {"ruff", "uv", "pytest", "mypy", "black", "coverage", "poetry"}:
            has_user_a = any(x.get("label") == "user" and x.get("exists") for x in sa)
            has_user_b = any(x.get("label") == "user" and x.get("exists") for x in sb)
            has_project = any(x.get("label") == "project" and x.get("exists") for x in sa + sb)
            if has_project and (has_user_a != has_user_b):
                side = "A" if has_user_a else "B"
                lines.append((
                    3,
                    f"{tool.upper()}  IGNORED   user config exists on {side} but project config takes precedence",
                ))
                lines.append((4, "            effect: none — listed so you don't chase it"))

    env_a, env_b = a.get("environment", {}), b.get("environment", {})
    env_diffs = []
    for key in sorted(set(env_a) | set(env_b)):
        av, bv = env_a.get(key), env_b.get(key)
        if av == bv:
            continue
        severity, effect = effect_for(key)
        env_diffs.append((0, f"  DIFFERS   {key}    {display_value(av)} → {display_value(bv)}"))
        env_diffs.append((2, f"            effect: {effect} [{severity}]"))
    if env_diffs:
        lines.append((0, "SHELL / ENVIRONMENT"))
        lines.extend(env_diffs)

    keys_a = {x["name"]: x for x in a.get("ssh_keys", [])}
    keys_b = {x["name"]: x for x in b.get("ssh_keys", [])}
    ssh_diffs = []
    for name in sorted(set(keys_a) | set(keys_b)):
        left, right = keys_a.get(name), keys_b.get(name)
        if left == right:
            continue
        av = f"{left['mode']:04o}" if left else "absent"
        bv = f"{right['mode']:04o}" if right else "absent"
        ssh_diffs.append((0, f"  DIFFERS   SSH key {name} mode    {av} → {bv}"))
        ssh_diffs.append((
            2,
            "            effect: OpenSSH may reject a private key with unsafe permissions. [behavioral]",
        ))
    if ssh_diffs:
        lines.append((0, "SSH KEY PERMISSIONS"))
        lines.extend(ssh_diffs)

    # Severity-first ordering while retaining stable order within each severity.
    indexed = list(enumerate(lines))
    indexed.sort(key=lambda pair: (pair[1][0], pair[0]))
    rendered = [text for _, (_, text) in indexed]
    behavioral_count = sum(1 for _, text in lines if text.startswith("  DIFFERS"))
    ignored_count = sum(1 for _, text in lines if "IGNORED" in text)
    if not rendered:
        rendered = ["No differences found."]
    available = MAX_REPORT_LINES - 1
    if len(rendered) > available:
        rendered = rendered[: available - 1] + [f"  … {len(lines) - (available - 1)} more report lines omitted"]
    rendered.append(f"SUMMARY  {behavioral_count} differences, {ignored_count} benign shadowed config")
    return rendered


def load_snapshot(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if data.get("snapshot_version") != SNAPSHOT_VERSION:
        msg = f"{path}: unsupported snapshot version"
        raise ValueError(msg)
    return data


def remote_snapshot(host: str, tools: str | None) -> dict[str, Any]:
    import subprocess

    if not re.fullmatch(r"[A-Za-z0-9_.@:-]+", host):
        msg = "Invalid SSH host syntax."
        raise ValueError(msg)
    command = ["ssh", "--", host, "config-diff", "capture", "--json"]
    if tools:
        command.extend(["--tool", tools])
    proc = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
    if proc.returncode:
        msg = "Remote capture failed. Install config-diff on the host; remote mode does not scrape configuration files."
        raise RuntimeError(msg)
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        msg = "Remote config-diff did not return valid JSON."
        raise RuntimeError(msg) from exc


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="config-diff", description="Compare behavior-relevant machine configuration snapshots."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    cap = sub.add_parser("capture", help="capture a reviewable, redacted snapshot")
    cap.add_argument("-o", "--output", help="write JSON snapshot to this path")
    cap.add_argument("-j", "--json", action="store_true", help="write snapshot JSON to stdout")
    cap.add_argument("-t", "--tool", help="comma-separated tools to capture")
    cap.add_argument("--home", help="HOME directory to inspect (useful for fixtures)")
    cap.add_argument("-r", "--repo", help="repository directory; defaults to current directory")

    cmp = sub.add_parser("compare", help="compare two snapshots or a local snapshot to SSH")
    cmp.add_argument("snapshot_a", nargs="?", help="first snapshot JSON")
    cmp.add_argument("snapshot_b", nargs="?", help="second snapshot JSON")
    cmp.add_argument("-s", "--ssh", help="capture the other machine over SSH (tool must be installed there)")
    cmp.add_argument("-T", "--tool", help="comma-separated tools to compare")

    args = parser.parse_args()
    try:
        if args.command == "capture":
            data = capture(args)
            text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
            if args.output:
                Path(args.output).write_text(text, encoding="utf-8")
                if not args.json:
                    print(f"Snapshot written to {args.output}")
            else:
                sys.stdout.write(text)
            return 0

        if args.command == "compare":
            if not args.snapshot_a:
                parser.error("compare requires snapshot_a")
            first = load_snapshot(args.snapshot_a)
            if args.ssh:
                second = remote_snapshot(args.ssh, args.tool)
            elif args.snapshot_b:
                second = load_snapshot(args.snapshot_b)
            else:
                parser.error("provide snapshot_b or --ssh HOST")
            selected = [x.strip().lower() for x in args.tool.split(",")] if args.tool else None
            print(f"Effects catalog: {EFFECTS_VERSION}")
            print("\n".join(compare_snapshots(first, second, selected)))
            return 0
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"config-diff: error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
