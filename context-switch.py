#!/data/data/com.termux/files/usr/bin/env python

"""
switch — start and manage local development projects.

Python 3.11+.
Linux MVP.

Shell integration is required for `switch <project>` to change your
shell's directory and environment:

eval "$(switch init --shell bash)" # add to ~/.bashrc eval "$(switch
init --shell zsh)" # add to ~/.zshrc

Then use `switch shop`.
The integration is printed, never written to your shell configuration
automatically.
Progress goes to stderr; the shell snippet goes to stdout.
Use `switch shop --plain` for a human-readable report instead.

Project files live in ~/.config/switch/projects/*.toml by default.

"""

from __future__ import annotations
import argparse
import contextlib
from datetime import datetime, timezone
from fnmatch import translate
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import socket
import sys
import time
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


CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "switch" / "projects"
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "switch"
STATE_FILE = STATE_DIR / "state.json"
SETUP_INPUTS: tuple[str, str, str] = ("pyproject.toml", "uv.lock", "package.json")


class SwitchError(Exception):
    """An expected, actionable user-facing error."""


def info(message: str) -> None:
    print(f"switch: {message}", file=sys.stderr)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_state() -> dict[str, Any]:
    try:
        data = json.loads(STATE_FILE.read_text())
        if isinstance(data, dict):
            data.setdefault("projects", {})
            return data
    except FileNotFoundError:
        pass
    except (OSError, json.JSONDecodeError) as exc:
        msg = f"cannot read state file {STATE_FILE}: {exc}"
        raise SwitchError(msg) from exc
    return {"projects": {}}


def write_state(state: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    temp = STATE_FILE.with_suffix(".tmp")
    try:
        temp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
        os.chmod(temp, 0o600)
        temp.replace(STATE_FILE)
    except OSError as exc:
        msg = f"cannot write state file {STATE_FILE}: {exc}"
        raise SwitchError(msg) from exc


def project_state(state: dict[str, Any], name: str) -> dict[str, Any]:
    projects = state.setdefault("projects", {})
    return projects.setdefault(name, {"services": {}})


def config_files() -> list[Path]:
    if not CONFIG_DIR.exists():
        return []
    return sorted(_scandir_glob(CONFIG_DIR, "*.toml"))


def load_projects() -> dict[str, dict[str, Any]]:
    import tomllib

    projects: dict[str, dict[str, Any]] = {}

    for path in config_files():
        name = path.stem
        try:
            raw = tomllib.loads(path.read_text())
        except (OSError, tomllib.TOMLDecodeError) as exc:
            msg = f"cannot read project config {path}: {exc}"
            raise SwitchError(msg) from exc

        project = raw.get("project")
        if not isinstance(project, dict) or not project.get("dir"):
            msg = f"{path}: [project] must define dir"
            raise SwitchError(msg)

        directory = Path(os.path.expandvars(str(project["dir"]))).expanduser()
        if not directory.is_absolute():
            directory = (path.parent / directory).resolve()
        else:
            directory = directory.resolve()

        services = raw.get("services", {})
        if not isinstance(services, dict):
            msg = f"{path}: [services] must be a table"
            raise SwitchError(msg)

        for service_name, service in services.items():
            if not isinstance(service, dict):
                msg = f"{path}: service {service_name!r} must be a table"
                raise SwitchError(msg)
            service_type = service.get("type")
            if service_type not in ("docker", "process"):
                msg = f"{path}: service {service_name!r} type must be docker or process"
                raise SwitchError(msg)
            if service_type == "docker" and not service.get("service"):
                msg = f"{path}: docker service {service_name!r} needs a service name"
                raise SwitchError(msg)
            if service_type == "process" and not service.get("cmd"):
                msg = f"{path}: process service {service_name!r} needs cmd"
                raise SwitchError(msg)
            port = service.get("port")
            if port is not None and (not isinstance(port, int) or not 1 <= port <= 65535):
                msg = f"{path}: service {service_name!r} port must be between 1 and 65535"
                raise SwitchError(msg)

        project["dir"] = str(directory)
        projects[name] = {
            "name": name,
            "path": path,
            "project": project,
            "env": raw.get("env", {}),
            "services": services,
            "hooks": raw.get("hooks", {}),
        }

    # Catch ambiguous configured ports before starting anything.
    declared: dict[int, tuple[str, str]] = {}
    for name, cfg in projects.items():
        for service_name, service in cfg["services"].items():
            port = service.get("port")
            if port is None:
                continue
            if port in declared:
                other_project, other_service = declared[port]
                msg = f"port {port} is declared by both {other_project}.{other_service} and {name}.{service_name}"
                raise SwitchError(msg)
            declared[port] = (name, service_name)

    return projects


def resolve_env_value(value: Any, config_path: Path) -> str:
    """Resolve literal values and ${env:NAME}/${file:path} references."""
    text = str(value)
    output: list[str] = []
    pos = 0
    while True:
        start = text.find("${", pos)
        if start < 0:
            output.append(text[pos:])
            break
        output.append(text[pos:start])
        end = text.find("}", start + 2)
        if end < 0:
            msg = f"{config_path}: unterminated environment reference"
            raise SwitchError(msg)
        reference = text[start + 2 : end]
        if reference.startswith("env:"):
            key = reference[4:]
            if not key or key not in os.environ:
                msg = f"{config_path}: environment variable {key!r} is not set"
                raise SwitchError(msg)
            replacement = os.environ[key]
        elif reference.startswith("file:"):
            file_name = reference[5:]
            file_path = Path(file_name).expanduser()
            if not file_path.is_absolute():
                file_path = config_path.parent / file_path
            try:
                replacement = file_path.read_text().rstrip("\r\n")
            except OSError as exc:
                msg = f"{config_path}: cannot read secret file {file_path}: {exc}"
                raise SwitchError(msg) from exc
        else:
            msg = f"{config_path}: unsupported reference ${{{reference}}}; use ${{env:NAME}} or ${{file:path}}"
            raise SwitchError(msg)
        output.append(replacement)
        pos = end + 1
    return "".join(output)


def setup_digest(directory: Path) -> str:
    digest = hashlib.sha256()
    for name in SETUP_INPUTS:
        path = directory / name
        digest.update(name.encode())
        if path.is_file():
            digest.update(b"\0present\0")
            digest.update(path.read_bytes())
        else:
            digest.update(b"\0absent\0")
    return digest.hexdigest()


def run_setup(cfg: dict[str, Any], state: dict[str, Any], env: dict[str, str]) -> None:
    import subprocess

    command = cfg["hooks"].get("setup")
    if not command:
        return

    directory = Path(cfg["project"]["dir"])
    digest = setup_digest(directory)
    entry = project_state(state, cfg["name"])
    if entry.get("setup_digest") == digest:
        info(f"{cfg['name']}: setup inputs unchanged; skipping setup")
        return

    info(f"{cfg['name']}: running setup hook")
    result = subprocess.run(
        str(command), shell=True, cwd=directory, env=env, stdin=None, stdout=sys.stderr, stderr=sys.stderr
    )
    if result.returncode:
        msg = f"{cfg['name']}: setup hook failed with exit code {result.returncode}"
        raise SwitchError(msg)
    entry["setup_digest"] = digest


def tcp_healthy(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def parse_health(value: Any) -> tuple[str, int] | None:
    if not value:
        return None
    text = str(value)
    if not text.startswith("tcp:"):
        msg = f"unsupported health check {text!r}; use tcp:HOST:PORT"
        raise SwitchError(msg)
    address = text[4:]
    try:
        host, port_text = address.rsplit(":", 1)
        return host, int(port_text)
    except (ValueError, TypeError) as exc:
        msg = f"invalid TCP health check {text!r}"
        raise SwitchError(msg) from exc


def port_is_free(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
        return True
    except OSError:
        return False


def next_free_port(port: int) -> int | None:
    for candidate in range(port + 1, min(port + 101, 65536)):
        if port_is_free(candidate):
            return candidate
    return None


def proc_start_time(pid: int) -> str | None:
    """Read Linux /proc start time (field 22), guarding against PID reuse."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        # comm (field 2) may contain spaces and parentheses.
        rest = stat[stat.rfind(")") + 2 :].split()
        return rest[19]  # field 22; rest begins with field 3
    except (OSError, IndexError):
        return None


def process_is_alive(record: dict[str, Any]) -> bool:
    try:
        pid = int(record["pid"])
    except (KeyError, TypeError, ValueError):
        return False
    recorded_start = record.get("start_time")
    if not recorded_start or proc_start_time(pid) != str(recorded_start):
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def wait_for_health(record: dict[str, Any], health: tuple[str, int] | None) -> bool:
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        if not process_is_alive(record):
            return False
        if health is None or tcp_healthy(*health):
            return True
        time.sleep(0.15)
    return health is None or tcp_healthy(*health)


def docker_base(cfg: dict[str, Any], service: dict[str, Any]) -> list[str]:
    docker = shutil.which("docker")
    if not docker:
        msg = "Docker CLI not found; install Docker or remove docker services"
        raise SwitchError(msg)
    compose = str(service.get("compose", "compose.yaml"))
    compose_path = Path(compose).expanduser()
    if not compose_path.is_absolute():
        compose_path = Path(cfg["project"]["dir"]) / compose_path
    if not compose_path.is_file():
        msg = f"{cfg['name']}: compose file not found: {compose_path}"
        raise SwitchError(msg)
    return [docker, "compose", "-p", cfg["name"], "-f", str(compose_path)]


def docker_running_services(cfg: dict[str, Any], service: dict[str, Any]) -> set[str]:
    import subprocess

    command = docker_base(cfg, service) + ["ps", "--services", "--filter", "status=running"]
    try:
        result = subprocess.run(
            command, cwd=cfg["project"]["dir"], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = f"{cfg['name']}: cannot query Docker Compose: {exc}"
        raise SwitchError(msg) from exc
    if result.returncode:
        detail = result.stderr.strip().splitlines()
        message = detail[-1] if detail else "Docker Compose command failed"
        msg = f"{cfg['name']}: Docker is unavailable: {message}"
        raise SwitchError(msg)
    return set(result.stdout.split())


def start_docker_service(
    cfg: dict[str, Any], service_name: str, service: dict[str, Any], state: dict[str, Any]
) -> None:
    import subprocess

    compose_name = str(service["service"])
    running = docker_running_services(cfg, service)
    if compose_name in running:
        info(f"{cfg['name']}.{service_name}: already running")
    else:
        info(f"{cfg['name']}.{service_name}: starting Docker service")
        command = docker_base(cfg, service) + ["up", "-d", compose_name]
        result = subprocess.run(
            command, cwd=cfg["project"]["dir"], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60
        )
        if result.returncode:
            detail = result.stderr.strip().splitlines()
            message = detail[-1] if detail else "docker compose up failed"
            if "daemon" in message.lower() or "connect" in message.lower():
                msg = f"{cfg['name']}: Docker daemon is unavailable: {message}"
                raise SwitchError(msg)
            msg = f"{cfg['name']}.{service_name}: {message}"
            raise SwitchError(msg)

    entry = project_state(state, cfg["name"])
    entry.setdefault("services", {})[service_name] = {
        "type": "docker",
        "compose": str(service.get("compose", "compose.yaml")),
        "service": compose_name,
        "port": service.get("port"),
        "started_at": utc_now(),
    }


def start_process_service(
    cfg: dict[str, Any], service_name: str, service: dict[str, Any], state: dict[str, Any], env: dict[str, str]
) -> None:
    import subprocess

    entry = project_state(state, cfg["name"])
    services = entry.setdefault("services", {})
    record = services.get(service_name, {})

    health = parse_health(service.get("health"))
    if record.get("type") == "process" and process_is_alive(record):
        if wait_for_health(record, health):
            info(f"{cfg['name']}.{service_name}: already running")
            return
        info(f"{cfg['name']}.{service_name}: running process is unhealthy; restarting")
        stop_process(record)

    port = service.get("port")
    if port and not port_is_free(port):
        alternative = next_free_port(port)
        suffix = f"; next free candidate: {alternative}" if alternative else ""
        msg = f"{cfg['name']}.{service_name}: port {port} is occupied by a process not managed by switch{suffix}"
        raise SwitchError(msg)

    log_dir = STATE_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{cfg['name']}-{service_name}.log"
    try:
        log_file = log_path.open("ab")
        proc = subprocess.Popen(
            str(service["cmd"]),
            shell=True,
            cwd=cfg["project"]["dir"],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        log_file.close()
    except OSError as exc:
        msg = f"{cfg['name']}.{service_name}: cannot start process: {exc}"
        raise SwitchError(msg) from exc

    start_time = None
    for _ in range(20):
        start_time = proc_start_time(proc.pid)
        if start_time:
            break
        time.sleep(0.025)

    record = {
        "type": "process",
        "pid": proc.pid,
        "start_time": start_time,
        "port": port,
        "log": str(log_path),
        "started_at": utc_now(),
    }
    services[service_name] = record
    if not wait_for_health(record, health):
        stop_process(record)
        services.pop(service_name, None)
        msg = f"{cfg['name']}.{service_name}: process failed its health check; see {log_path}"
        raise SwitchError(msg)
    info(f"{cfg['name']}.{service_name}: started (pid {proc.pid})")


def stop_process(record: dict[str, Any]) -> None:
    if not process_is_alive(record):
        return
    pid = int(record["pid"])
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if not process_is_alive(record):
            return
        time.sleep(0.1)
    if process_is_alive(record):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(pid, signal.SIGKILL)


def check_declared_port(cfg: dict[str, Any], service_name: str, service: dict[str, Any], state: dict[str, Any]) -> None:
    port = service.get("port")
    if not port:
        return

    record = project_state(state, cfg["name"]).get("services", {}).get(service_name, {})
    if record.get("type") == "process" and process_is_alive(record):
        return
    if record.get("type") == "docker":
        # Docker's own published port makes the bind test fail, so first check
        # whether this project's Compose service is already running.
        if str(record.get("service")) in docker_running_services(cfg, service):
            return

    if not port_is_free(port):
        alternative = next_free_port(port)
        suggestion = f" The next free candidate is {alternative}." if alternative else ""
        msg = f"{cfg['name']}.{service_name}: port {port} is occupied by a process not managed by switch.{suggestion}"
        raise SwitchError(msg)


def prepare_project(cfg: dict[str, Any], state: dict[str, Any], no_services: bool) -> tuple[dict[str, str], list[str]]:
    directory = Path(cfg["project"]["dir"])
    if not directory.is_dir():
        msg = f"{cfg['name']}: project directory does not exist: {directory}"
        raise SwitchError(msg)

    env = os.environ.copy()
    resolved: dict[str, str] = {}
    for key, value in cfg["env"].items():
        if not str(key).replace("_", "a").isalnum() or str(key)[0].isdigit():
            msg = f"{cfg['name']}: invalid environment variable name {key!r}"
            raise SwitchError(msg)
        resolved[str(key)] = resolve_env_value(value, cfg["path"])
        env[str(key)] = resolved[str(key)]

    run_setup(cfg, state, env)

    if not no_services:
        for service_name, service in cfg["services"].items():
            check_declared_port(cfg, service_name, service, state)
            if service["type"] == "docker":
                start_docker_service(cfg, service_name, service, state)
            else:
                start_process_service(cfg, service_name, service, state, env)

    branch = git_branch(directory)
    entry = project_state(state, cfg["name"])
    entry["last_used"] = utc_now()
    entry["last_branch"] = branch
    write_state(state)

    shell_commands = [f"cd -- {shlex.quote(str(directory))}"]
    for key, value in resolved.items():
        shell_commands.append(f"export {key}={shlex.quote(value)}")

    editor = cfg["project"].get("editor")
    if editor:
        editor_args = shlex.split(str(editor))
        if editor_args:
            shell_commands.append("command " + " ".join(shlex.quote(arg) for arg in editor_args))
    return env, shell_commands


def git_branch(directory: Path) -> str | None:
    import subprocess

    try:
        result = subprocess.run(
            ["git", "-C", str(directory), "branch", "--show-current"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        branch = result.stdout.strip()
        return branch or None
    except (OSError, subprocess.TimeoutExpired):
        return None


def down_project(name: str, cfg: dict[str, Any], state: dict[str, Any]) -> None:
    import subprocess

    entry = project_state(state, name)
    records = entry.get("services", {})
    docker_groups: dict[tuple[str, str], list[tuple[str, dict[str, Any]]]] = {}

    for service_name, record in list(records.items()):
        if record.get("type") == "process":
            if process_is_alive(record):
                info(f"{name}.{service_name}: stopping process")
                stop_process(record)
            records.pop(service_name, None)
        elif record.get("type") == "docker":
            docker_groups.setdefault((str(record.get("compose", "compose.yaml")), str(record["service"])), []).append((
                service_name,
                record,
            ))

    for (compose_file, compose_service), owned in docker_groups.items():
        service_config = {"compose": compose_file, "type": "docker"}
        try:
            running = docker_running_services(cfg, service_config)
            if compose_service in running:
                info(f"{name}.{owned[0][0]}: stopping Docker service")
                command = docker_base(cfg, service_config) + ["stop", compose_service]
                result = subprocess.run(
                    command,
                    cwd=cfg["project"]["dir"],
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=60,
                )
                if result.returncode:
                    detail = result.stderr.strip().splitlines()
                    message = detail[-1] if detail else "docker compose stop failed"
                    msg = f"{name}: could not stop owned service: {message}"
                    raise SwitchError(msg)
        except SwitchError:
            raise
        for service_name, _ in owned:
            records.pop(service_name, None)

    write_state(state)
    info(f"{name}: stopped switch-managed services")


def status(projects: dict[str, dict[str, Any]], state: dict[str, Any]) -> str:
    lines: list[str] = []
    for name, cfg in projects.items():
        entry = project_state(state, name)
        branch = entry.get("last_branch") or "unknown"
        lines.append(f"{name}  {cfg['project']['dir']}  branch: {branch}")
        records = entry.get("services", {})
        if not cfg["services"]:
            lines.append("  (no configured services)")
            continue
        for service_name, service in cfg["services"].items():
            record = records.get(service_name, {})
            if service["type"] == "process":
                running = process_is_alive(record) if record.get("type") == "process" else False
                state_text = f"running (pid {record['pid']})" if running else "stopped"
            else:
                try:
                    running = str(service["service"]) in docker_running_services(cfg, service)
                    state_text = "running" if running else "stopped"
                except SwitchError as exc:
                    state_text = f"unknown ({exc})"
            port = service.get("port")
            suffix = f", port {port}" if port else ""
            lines.append(f"  {service_name}: {state_text}{suffix}")
    return "\n".join(lines) if lines else f"No projects configured in {CONFIG_DIR}"


def list_projects(projects: dict[str, dict[str, Any]], state: dict[str, Any]) -> str:
    if not projects:
        return f"No projects configured in {CONFIG_DIR}"
    rows = []
    for name, cfg in projects.items():
        entry = project_state(state, name)
        last_used = entry.get("last_used", "never")
        branch = entry.get("last_branch") or "-"
        rows.append(f"{name:20} {last_used:25} {branch}  {cfg['project']['dir']}")
    return "PROJECT              LAST USED                 BRANCH  DIRECTORY\n" + "\n".join(rows)


def shell_init(shell: str) -> str:
    if shell in ("bash", "zsh"):
        return (
            "# Add this function to your shell startup file; do not run it as a "
            "standalone command.\n"
            'switch() { eval "$(command switch \\"$@\\")"; }\n'
        )
    if shell == "fish":
        return (
            "# Add this function to ~/.config/fish/config.fish\n"
            "function switch\n"
            "    eval (command switch $argv | string collect)\n"
            "end\n"
        )
    msg = f"unsupported shell {shell!r}; choose bash, zsh, or fish"
    raise SwitchError(msg)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="switch", description="Start a configured project; use `switch init --shell bash` first."
    )
    parser.add_argument("target", nargs="?", help="project name, status, down, ls, or init")
    parser.add_argument("extra", nargs="*", help=argparse.SUPPRESS)
    parser.add_argument("-n", "--no-editor", action="store_true", help="do not open the editor")
    parser.add_argument("-N", "--no-services", action="store_true", help="do not start services")
    parser.add_argument("-p", "--plain", action="store_true", help="print a human report, not shell code")
    parser.add_argument("-s", "--shell", choices=("bash", "zsh", "fish"), help="shell for init")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    target = args.target

    try:
        if target == "init":
            if not args.shell:
                msg = "usage: switch init --shell bash|zsh|fish"
                raise SwitchError(msg)
            print(shell_init(args.shell), end="")
            return 0

        projects = load_projects()
        state = read_state()

        if target in ("status", "ls"):
            report = status(projects, state) if target == "status" else list_projects(projects, state)
            print(report)
            return 0

        if target == "down":
            names = args.extra or list(projects)
            if not names:
                info("no configured projects")
                return 0
            for name in names:
                if name not in projects:
                    msg = f"unknown project {name!r}"
                    raise SwitchError(msg)
                down_project(name, projects[name], state)
            return 0

        if not target:
            msg = "usage: switch <project> [--no-editor] [--no-services] [--plain]"
            raise SwitchError(msg)

        if target not in projects:
            available = ", ".join(sorted(projects)) or "none"
            msg = f"unknown project {target!r}; configured projects: {available}"
            raise SwitchError(msg)

        cfg = projects[target]
        _, commands = prepare_project(cfg, state, args.no_services)
        if args.no_editor:
            commands = [line for line in commands if not (line.startswith("command ") and cfg["project"].get("editor"))]

        if args.plain:
            print(f"Ready: {target} ({cfg['project']['dir']})")
            for command in commands:
                print(f"  {command}")
        else:
            # Stdout is reserved for shell code so eval never receives progress text.
            print("\n".join(commands))
        return 0

    except SwitchError as exc:
        info(str(exc))
        return 2
    except KeyboardInterrupt:
        info("interrupted")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
