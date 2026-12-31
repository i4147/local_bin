#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: context-switch.py implements "switch", a CLI that starts and
manages local development projects defined as TOML files -- resolving env/secrets, running a
digest-guarded setup hook, starting docker-compose or process services with health checks and
port management, tracking state in JSON, and emitting shell code (cd/exports/editor) that a
shell wrapper evals, plus status/ls/down subcommands and shell-init snippets.

PURPOSE & SCOPE
- Single-file Python 3.11+ CLI in a Linux/Termux bin repo; first line is the Termux env-python
  shebang (hash-bang followed by /data/data/com.termux/files/usr/bin/env python); begins with
  "from __future__ import annotations".
- Stdlib only: argparse, contextlib, datetime, fnmatch.translate, hashlib, json, os,
  pathlib.Path, re, shlex, shutil, signal, socket, sys, time, typing; tomllib and subprocess
  imported lazily; collections.abc.Iterator under TYPE_CHECKING.
- Paths: CONFIG_DIR = XDG_CONFIG_HOME (default ~/.config) / "switch" / "projects" holding
  one TOML per project; STATE_DIR = XDG_STATE_HOME (default ~/.local/state) / "switch";
  STATE_FILE = STATE_DIR / "state.json"; service logs in STATE_DIR/logs/ named
  "{project}-{service}.log". SETUP_INPUTS = ("pyproject.toml", "uv.lock", "package.json")
  drive the setup-skip digest.
- Progress messages go to stderr (info() prints "switch: {message}"); stdout is reserved for
  shell code so "eval "$(switch ...)" stays clean; --plain prints a human report instead.

FUNCTIONAL REQUIREMENTS
- Project config (load_projects): every *.toml under CONFIG_DIR (sorted); the file stem is the
  project name. Required [project] table with "dir" (expandvars + expanduser; relative paths
  resolve against the config file's directory); optional "editor". [env] maps variable names
  to values; [hooks] may define "setup"; [services.NAME] tables have type "docker" (requires
  "service"; optional "compose" defaulting to "compose.yaml"; optional port) or "process"
  (requires "cmd" run via shell; optional health "tcp:HOST:PORT"; optional port). Ports must
  be ints in [1, 65535]; the same port may not be declared by two services across all
  projects. Validation failures raise SwitchError with messages like "{path}: [project] must
  define dir", "{path}: service {name!r} type must be docker or process", "{path}: docker
  service {name!r} needs a service name", "{path}: process service {name!r} needs cmd",
  "{path}: service {name!r} port must be between 1 and 65535", "port {port} is declared by
  both {proj}.{svc} and {proj}.{svc}", or "cannot read project config {path}: {exc}".
- Env resolution (resolve_env_value): string values may embed ${env:NAME} (variable must
  already be set, else "{path}: environment variable {name!r} is not set") and ${file:path}
  (path expandusered, relative to the config file's directory; file content with trailing
  newlines stripped; unreadable -> "{path}: cannot read secret file {file}: {exc}").
  Unterminated references and other forms raise SwitchError ("{path}: unterminated
  environment reference" / "{path}: unsupported reference ...; use ${env:NAME} or
  ${file:path}"). Variable names must be alphanumeric/underscore and not start with a digit.
- Setup hook (run_setup): skipped when hooks.setup is absent; skipped with the message
  "{project}: setup inputs unchanged; skipping setup" when the sha256 digest of the
  SETUP_INPUTS files (each file name plus "present"/"absent" markers and, when present, the
  file bytes) matches the stored setup_digest. Otherwise runs the command with shell=True in
  the project directory with the resolved environment, stdout/stderr redirected to stderr;
  nonzero exit raises "{project}: setup hook failed with exit code {code}"; on success the
  digest is stored.
- Docker services: docker_base builds ["docker", "compose", "-p", {project}, "-f",
  {compose path}] (docker resolved via shutil.which; missing CLI raises "Docker CLI not
  found; install Docker or remove docker services"; compose file relative to the project
  dir; missing file raises "{project}: compose file not found: {path}"). Running services are
  queried via "ps --services --filter status=running" (8 s timeout; failures raise
  "{project}: Docker is unavailable: {last stderr line}" or "cannot query Docker Compose:
  {exc}"). Starting uses "up -d {service}" (60 s timeout); errors mentioning "daemon" or
  "connect" raise "{project}: Docker daemon is unavailable: {message}" else
  "{project}.{service}: {message}". A state record {type: docker, compose, service, port,
  started_at} is written per service.
- Process services: if the state record is a live process, wait for health (8 s deadline,
  0.15 s poll, TCP connect with 0.4 s timeout when a health check is configured, liveness =
  pid + /proc start-time field 22 match + kill(pid, 0)); healthy -> "{project}.{service}:
  already running", unhealthy -> stop and restart. A declared port held by something else
  raises "{project}.{service}: port {port} is occupied by a process not managed by switch"
  (plus "; next free candidate: {n}" when a free port is found in the next 100 numbers;
  next_free_port scans port+1..min(port+100, 65535) with a SO_REUSEADDR bind test). The
  command runs via subprocess.Popen(shell=True, cwd=project dir, env=resolved environment,
  stdin=DEVNULL, stdout=append-mode log file, stderr=STDOUT, start_new_session=True); the
  /proc start time is polled up to 20 times with 0.025 s sleeps; a health-check failure stops
  the process, drops the record and raises "{project}.{service}: process failed its health
  check; see {log path}"; success logs "{project}.{service}: started (pid {pid})".
- Stopping (stop_process): SIGTERM to the process group (os.killpg, sessions make pid ==
  pgid), up to 3 s grace polling at 0.1 s, then SIGKILL. down_project stops all recorded
  process services and, grouped by (compose file, compose service), stops running Docker
  services via "stop {service}" (60 s timeout; failure raises "{project}: could not stop
  owned service: {message}"), removes the records, writes state and prints "{project}:
  stopped switch-managed services".
- prepare_project: verifies the directory exists ("{project}: project directory does not
  exist: {dir}"), resolves env over a copy of os.environ, runs the setup hook, then (unless
  --no-services) for each service checks the declared port (a live own process or a running
  own compose service exempts it; otherwise an occupied port raises "{project}.{service}:
  port {port} is occupied by a process not managed by switch." plus " The next free
  candidate is {n}." when found) and starts it. Records last_used (UTC isoformat, second
  precision) and last_branch (git -C {dir} branch --show-current, 2 s timeout, None-safe) in
  state, then writes state atomically. Returns shell commands: "cd -- {quoted dir}", one
  "export {NAME}={quoted value}" per resolved env var, and, when [project] editor is set and
  parses via shlex.split, "command {quoted editor command}".
- State (read_state/write_state): JSON at STATE_FILE; missing -> {"projects": {}}; corrupt or
  unreadable raises "cannot read state file {path}: {exc}". Writes go to a .tmp sibling with
  json.dumps(indent=2, sort_keys=True) + "\n", chmod 0o600, then atomic replace; write
  failures raise "cannot write state file {path}: {exc}". Per-project state lives under
  state["projects"][name] with a "services" dict.
- Reports: status prints per project "{name}  {dir}  branch: {branch or unknown}" plus, when
  no services are configured, "  (no configured services)", else per service "  {service}:
  running (pid {pid})|stopped|running|stopped|unknown ({error})" with an optional ", port
  {port}" suffix; empty config prints "No projects configured in {CONFIG_DIR}". ls prints
  the fixed header "PROJECT              LAST USED                 BRANCH  DIRECTORY" and
  rows "{name:20} {last_used:25} {branch or -}  {dir}" (last_used defaults to "never").
- Shell init (switch init --shell bash|zsh|fish; missing --shell raises "usage: switch init
  --shell bash|zsh|fish"): for bash/zsh prints a leading comment line (hash-prefixed)
  "Add this function to your shell startup file; do not run it as a standalone command."
  followed by 'switch() { eval "$(command switch \"$@\")"; }' and a trailing newline; for
  fish a comment line "Add this function to ~/.config/fish/config.fish", then "function
  switch", "    eval (command switch $argv | string collect)", "end" and a trailing newline.
  Other shells raise "unsupported shell {shell!r}; choose bash, zsh, or fish". Output is
  printed, never written to any rc file.
- CLI (parse_args, prog "switch", description "Start a configured project; use `switch init
  --shell bash` first."): positional target (nargs="?", help "project name, status, down,
  ls, or init"); positional extra (nargs="*", help suppressed; used as down arguments);
  -n/--no-editor (do not open the editor); -N/--no-services (do not start services);
  -p/--plain (print a human report, not shell code); -s/--shell (choices bash, zsh, fish).
  Dispatch in main(): "init" prints the snippet; "status"/"ls" print the reports; "down"
  stops the named projects (or all when none given; "no configured projects" info when the
  config is empty; unknown names raise "unknown project {name!r}"); no target raises "usage:
  switch <project> [--no-editor] [--no-services] [--plain]"; an unknown project raises
  "unknown project {target!r}; configured projects: {sorted names or 'none'}". For a valid
  project: prepare, drop the editor command line when --no-editor (lines starting with
  "command " while the project configures an editor), then either print "Ready: {target}
  ({dir})" followed by two-space-indented commands (--plain) or print the commands joined by
  newlines for eval.
- Exit codes: 0 success; 2 any SwitchError (printed via info to stderr); 130 on
  KeyboardInterrupt ("interrupted"). __main__ guard: raise SystemExit(main()).

PUBLIC INTERFACE
- Constants: CONFIG_DIR, STATE_DIR, STATE_FILE, SETUP_INPUTS (exact forms above).
- class SwitchError(Exception): expected, actionable user-facing error.
- Functions (exact signatures): _scandir_glob(root: Path, pattern: str, *, recursive: bool =
  False) -> Iterator[Path] (os.scandir-based Path.glob/rglob drop-in; NotImplementedError for
  absolute patterns, ValueError for empty non-recursive patterns or non-component "**",
  nothing for non-directory roots); info(message: str) -> None; utc_now() -> str;
  read_state() -> dict[str, Any]; write_state(state: dict[str, Any]) -> None;
  project_state(state: dict[str, Any], name: str) -> dict[str, Any]; config_files() ->
  list[Path]; load_projects() -> dict[str, dict[str, Any]]; resolve_env_value(value: Any,
  config_path: Path) -> str; setup_digest(directory: Path) -> str; run_setup(cfg:
  dict[str, Any], state: dict[str, Any], env: dict[str, str]) -> None; tcp_healthy(host:
  str, port: int, timeout: float = 0.4) -> bool; parse_health(value: Any) -> tuple[str, int]
  | None; port_is_free(port: int, host: str = "127.0.0.1") -> bool; next_free_port(port:
  int) -> int | None; proc_start_time(pid: int) -> str | None; process_is_alive(record:
  dict[str, Any]) -> bool; wait_for_health(record: dict[str, Any], health: tuple[str, int] |
  None) -> bool; docker_base(cfg: dict[str, Any], service: dict[str, Any]) -> list[str];
  docker_running_services(cfg: dict[str, Any], service: dict[str, Any]) -> set[str];
  start_docker_service(cfg, service_name, service, state) -> None; start_process_service(
  cfg, service_name, service, state, env) -> None; stop_process(record: dict[str, Any]) ->
  None; check_declared_port(cfg, service_name, service, state) -> None; prepare_project(cfg,
  state, no_services: bool) -> tuple[dict[str, str], list[str]]; git_branch(directory: Path)
  -> str | None; down_project(name: str, cfg: dict[str, Any], state: dict[str, Any]) ->
  None; status(projects, state) -> str; list_projects(projects, state) -> str;
  shell_init(shell: str) -> str; parse_args(argv: list[str]) -> argparse.Namespace; main(
  argv: list[str] | None = None) -> int.

ARCHITECTURE & ALGORITHMS
- The loaded project config is a plain dict {name, path, project, env, services, hooks};
  state is a JSON document; both flow through every operation as explicit arguments.
- Process identity uses (pid, /proc/{pid}/stat field 22 start time) to guard against PID
  reuse; services run in their own session (start_new_session=True) so killpg targets the
  whole process group.
- The setup digest hashes file names plus present/absent markers and bytes, so any change to
  dependency manifests re-triggers the setup hook exactly once.
- Port management binds with SO_REUSEADDR to test availability and scans at most 100
  successive ports for a suggestion; it never assigns a port implicitly.
- _scandir_glob supplies the config-file listing (sorted, non-recursive "*.toml").

EDGE CASES & ERROR HANDLING
- All expected failures (bad config, missing directories, Docker unavailable, occupied
  ports, failed hooks/health checks) raise SwitchError and exit 2 with a "switch: " prefixed
  stderr line; nothing raises raw tracebacks.
- Missing state file is a fresh start; corrupt state is a hard error.
- Unhealthy-but-alive processes are restarted; failed health checks roll the record back and
  stop the process.
- git_branch and /proc reads fail soft (None / not alive); PermissionError on kill(pid, 0)
  still counts as alive.
- The health check grammar is exactly "tcp:HOST:PORT"; anything else is rejected.

NON-FUNCTIONAL
- Atomic, 0o600-mode state writes; logs append per service; stdout stays machine-clean for
  eval unless --plain is used.
- Deterministic config loading (sorted paths); all timestamps UTC.
- Linux-specific process management (/proc, killpg, sessions); intended for Linux and
  Termux, no Windows support."""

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
