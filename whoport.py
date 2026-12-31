#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: whoport.py -- "whyport", a Linux stdlib-only CLI that maps
local TCP/UDP ports to owning processes via /proc, enriches them with process ancestry, git
context, and Docker container matches, and can terminate owning process groups (SIGTERM then
SIGKILL) or watch for owner changes.

PURPOSE & SCOPE
- Single-file Python 3.11+ CLI for Linux/Termux (shebang
  "#!/data/data/com.termux/files/usr/bin/env python"); standard library only (pwd, procfs
  parsing, http.client over Unix sockets). argparse prog is "whyport".
- Read-only inspection by default; the only mutating path is --kill (signals a process
  group). Exit codes: 0 listener found / success; 1 no listener or nothing to kill; 2
  permission-denied /proc, unusable procfs, failed kill, or nothing killable with denied
  access; 130 on Ctrl-C.

PUBLIC INTERFACE (exact)
- Constants: TCP_STATES: dict[str, str] mapping 01 ESTABLISHED, 02 SYN_SENT, 03 SYN_RECV,
  04 FIN_WAIT1, 05 FIN_WAIT2, 06 TIME_WAIT, 07 CLOSE, 08 CLOSE_WAIT, 09 LAST_ACK, 0A LISTEN,
  0B CLOSING, 0C NEW_SYN_RECV; LISTEN_STATE: str = "0A"; PROC: str = "/proc".
- @dataclass(frozen=True) SocketInfo(protocol: str, local_address: str, port: int, state:
  str, inode: int).
- _decode_proc_address(value: str, ipv6: bool) -> str: hex -> bytes; IPv4 is little-endian
  (bytes reversed); IPv6 reverses each 32-bit word then formats via ipaddress.IPv6Address,
  printing the ipv4_mapped form when present.
- parse_proc_net(text: str, protocol: str, ipv6: bool = False) -> list[SocketInfo]: parse a
  /proc/net/{tcp,tcp6,udp,udp6} body; skip the header line; need >= 10 fields; local
  address:port from field 1 (hex port), state from field 3 (uppercased, mapped through
  TCP_STATES with the raw code as fallback), inode from field 9 (int); malformed lines are
  skipped; UDP state 07 renders as "UNCONN"; ALL states are kept (so a requested port can
  distinguish "not listening" from "in use").
- read_sockets() -> tuple[list[SocketInfo], list[str]]: read tcp, tcp6, udp, udp6 (protocol
  names tcp/udp, ipv6 flags); OSError collects "/proc/net/{name}: {exc}" into the error list.
- find_socket_pids(inodes: set[int]) -> tuple[dict[int, set[int]], bool]: scan every
  numeric /proc entry's fd directory, resolving symlinks of the form "socket:[inode]"; build
  inode -> set of PIDs; PermissionError on scandir or readlink sets the "denied" flag (also
  when /proc itself is unscannable); other OSErrors are skipped silently.
- _read_text(path: str) -> str | None: UTF-8 read with errors="replace"; OSError -> None.
- read_process(pid: int) -> dict[str, Any]: procfs facts, missing details as None. Keys:
  pid, name, cmd, cwd, user, ppid, pgid, started_at, start_ticks, process_group. Parse
  /proc/{pid}/stat by splitting at the LAST ")" (comm may contain spaces/parens): name is
  inside the parens, then fields from close+2 where ppid = field[1], pgid = field[2],
  start_ticks = field[19]. cmdline (NUL-split bytes, UTF-8 replace) joined by spaces,
  falling back to the comm name. cwd via os.readlink. user from the "Uid:" line of
  /proc/{pid}/status via pwd.getpwuid (fallback: the numeric uid). started_at = /proc/stat
  "btime" + start_ticks / os.sysconf("SC_CLK_TCK"), rendered as local-time
  isoformat(timespec="seconds"). process_group mirrors pgid.
- process_chain(pid: int, limit: int = 20) -> list[dict[str, Any]]: walk parents via ppid
  up to limit hops, stopping at PID <= 0 or a repeated PID (cycle guard).
- git_info(cwd: str | None) -> dict[str, Any] | None: None when cwd is falsy or any git
  call fails (subprocess, timeout 1, check True); otherwise run rev-parse --show-toplevel,
  rev-parse --abbrev-ref HEAD, rev-parse --short HEAD, and status --porcelain, returning
  {"root", "branch", "commit", "dirty": bool(status), "status": first 10 lines}.
- class UnixHTTPConnection(http.client.HTTPConnection): __init__(self, path: str, timeout:
  float = 0.5) calls super().__init__("localhost", timeout=timeout) and stores socket_path;
  connect() creates an AF_UNIX/SOCK_STREAM socket, sets the timeout, connects, assigns
  self.sock.
- docker_info(port: int) -> dict[str, Any]: socket path from DOCKER_HOST when it starts
  with "unix://" (prefix stripped) else "/var/run/docker.sock"; GET "/v1.43/containers/
  json?all=1" over the Unix connection; HTTP != 200 -> {"available": False, "reason":
  f"Docker API returned HTTP {status}"}; transport/JSON errors -> {"available": False,
  "reason": f"Docker socket unavailable: {exc}"}; containers whose Ports contain a
  PublicPort == port are inspected via "/v1.43/containers/{quoted id}/json" and mapped to
  {"name": first of Names, "id": first 12 chars, "compose_project": label
  com.docker.compose.project, "host_pid": State.Pid, "working_dir": Config.WorkingDir,
  "published_ports": Ports}; returns {"available": True, "containers": matches}.
- _docker_proxy_port(chain: list[dict[str, Any]]) -> bool: any chain process name is
  "docker-proxy" or "containerd-shim".
- build_results(sockets: list[SocketInfo], requested_port: int | None) -> tuple[list[dict[
  str, Any]], bool]: candidate sockets are those matching the requested port (all sockets
  when None) whose state is LISTEN, or protocol udp, or (port requested and state
  TIME_WAIT). Resolve owners via find_socket_pids over candidate inodes. Per socket, per
  owning PID (or the single value None when unattributed): build a row {protocol, address,
  port, state, inode, pid, process (chain[0]), parent_chain (process_chain, empty list when
  pid None), git (git_info of the process cwd), docker, note}; when the process name is
  "systemd" the note is "systemd owns this socket; use `systemctl list-sockets` to identify
  the activated service."; when the chain contains a Docker proxy, docker = docker_info(port);
  when no PID was found the note is "Socket inode is not visible in host process file
  descriptors; it may belong to another PID namespace or be inaccessible.".
- _duration(started_at: str | None) -> str | None: "{hours}h {minutes}m ago" or "{minutes}m
  ago" from an ISO timestamp (clamped at 0).
- format_result(row: dict[str, Any]) -> str: first line ":{port}  {PROTO} {state}  pid
  {pid or unknown}  {process name or unknown}"; then optional two-space-indented detail
  lines with 9-character labels: "cwd", "cmd", "user" (with "   started {started_at}
  ({duration})" when available), "parent" ("  parent   {pid}  {cmd or name or unknown}"
  when the chain has 2+ entries), "git" as "{root} @ {commit} (branch: {branch})" plus
  "   " + chr(8592) + " uncommitted changes" when dirty, "docker" (reason / one
  "container {name} (compose project: {project})" per match / "no matching published
  container found"), "note", and finally "  kill     whyport {port} --kill" whenever a PID
  is known.
- terminate_process_group(row: dict[str, Any], timeout: float, yes: bool) -> bool: refuse
  (stderr message, False) when pid or pgid is not an int ("Cannot kill: process or process
  group could not be determined."), when either is 1 ("Refusing to signal PID 1 or its
  process group."), or when pgid equals the current process group ("Refusing to signal the
  current terminal process group; start the target in its own process group first.").
  Confirm with input("Send SIGTERM to process group {pgid} (owner PID {pid})? [y/N] ")
  unless --yes (EOF or non-y/yes answer prints "Cancelled." and returns False). Send
  os.killpg(pgid, SIGTERM); ProcessLookupError -> "{pgid} no longer exists." True;
  PermissionError -> "Permission denied; try: sudo whyport {port} --kill" stderr False.
  Poll os.killpg(pgid, 0) every 0.1 s until the deadline (max(timeout, 0)); disappearance
  prints "{pgid} exited." and returns True; on timeout send SIGKILL printing "{pgid} did
  not exit in time; sent SIGKILL." (True), with the same ProcessLookupError/PermissionError
  handling.
- main() -> int; __main__ guard wraps raise SystemExit(main()) in try/except
  KeyboardInterrupt -> SystemExit(130).

CLI SURFACE (argparse; prog "whyport"; description "Show what owns a local port, and why.")
- port: nargs "?", type int, help "port number (1" + chr(8211) + "65535)".
- --all ("show all listening/bound ports"); --json ("emit stable JSON"); --kill ("terminate
  the owning process group"); --yes ("skip the --kill confirmation"); --timeout: float,
  default 5.0 ("seconds before SIGKILL (default: 5)"); --watch ("refresh when the owning
  PID changes").
- Validation via parser.error (exit 2): "port must be between 1 and 65535"; "provide a port
  or use --all"; "use either a port or --all, not both"; "--kill requires one port and
  cannot be combined with --all or --watch"; "--yes is only valid with --kill";
  "--timeout cannot be negative".

MAIN LOOP SEMANTICS
- Repeatedly (once, or every 1 s under --watch): read_sockets, build_results for the
  requested port (or None with --all). With a port, "listeners" = rows whose state is LISTEN
  or protocol is udp (TIME_WAIT is diagnostic only); with --all, listeners = all rows.
- --watch: compare the sorted tuple of owning PIDs against a stashed attribute
  (main._last_owners); on change print "\n[{local ISO seconds timestamp}]" then the rows
  joined by blank lines (or "No listener found on port {port}.") with flush=True; sleep 1 s
  and loop forever.
- --json: print json.dumps({"version": 1, "results": listeners}, indent=2, sort_keys=True).
- Text: rows joined with "\n\n". No listeners: with a port, ":{port} has TIME_WAIT sockets,
  but no listening process." when TIME_WAIT rows exist, else "No listener found on port
  {port}."; without a port, "No listening or bound ports found.".
- --kill: targets = listener rows with a PID; none -> stderr "No owning process could be
  identified; nothing to kill." and exit 2 when /proc access was denied else 1; kill each
  distinct pgid once via terminate_process_group; exit 0 when all succeeded else 2.
- Exit path: listeners present -> 0; denied /proc access -> stderr "Some /proc file
  descriptors were inaccessible; try running with sudo." and 2; procfs completely
  unreadable (errors and no sockets) -> best-effort fallback running "ss -H -ltnp"
  (timeout 1), printing its stdout and exiting 0 when nonempty else 1, or stderr "Could not
  read procfs or run `ss`." and 2 when that fails too; otherwise 1.

EDGE CASES & ERROR HANDLING
- Sockets in TIME_WAIT or owned by other PID namespaces are reported with explanatory notes
  rather than hidden.
- systemd-owned sockets get a systemctl hint; docker-proxy/containerd-shim chains trigger
  Docker API correlation.
- Kill safety: PID 1, its group, and the caller's own process group are never signalled.
- All /proc read failures degrade to null fields; pwd absence falls back to numeric UIDs.
- Unparseable /proc/net lines are skipped, never fatal.

NON-FUNCTIONAL
- Zero dependencies beyond CPython; works in Termux where /proc is readable.
- Deterministic ordering: PIDs sorted, pgids deduplicated, JSON keys sorted.
- Docker and git enrichment are time-boxed (1 s git timeouts, 0.5 s HTTP socket timeout).
- --watch polls once per second and only reprints on owner changes."""

from __future__ import annotations
import argparse
import contextlib
from dataclasses import dataclass
import datetime as dt
import http.client
import ipaddress
import json
import os
import pwd
import signal
import socket
import sys
import time
from typing import Any


TCP_STATES: dict[str, str] = {
    "01": "ESTABLISHED",
    "02": "SYN_SENT",
    "03": "SYN_RECV",
    "04": "FIN_WAIT1",
    "05": "FIN_WAIT2",
    "06": "TIME_WAIT",
    "07": "CLOSE",
    "08": "CLOSE_WAIT",
    "09": "LAST_ACK",
    "0A": "LISTEN",
    "0B": "CLOSING",
    "0C": "NEW_SYN_RECV",
}
LISTEN_STATE: str = "0A"
PROC: str = "/proc"


@dataclass(frozen=True)
class SocketInfo:
    protocol: str
    local_address: str
    port: int
    state: str
    inode: int


def _decode_proc_address(value: str, ipv6: bool) -> str:
    """Decode the little-endian address representation used by Linux procfs."""
    raw = bytes.fromhex(value)
    if ipv6:
        # /proc/net/tcp6 stores each 32-bit word in host byte order.
        raw = b"".join(raw[i : i + 4][::-1] for i in range(0, 16, 4))
        address = ipaddress.IPv6Address(raw)
        return str(address.ipv4_mapped or address)
    return str(ipaddress.IPv4Address(raw[::-1]))


def parse_proc_net(text: str, protocol: str, ipv6: bool = False) -> list[SocketInfo]:
    """Parse one /proc/net/{tcp,tcp6,udp,udp6} file."""
    sockets: list[SocketInfo] = []
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 10:
            continue
        try:
            address_hex, port_hex = fields[1].split(":")
            address = _decode_proc_address(address_hex, ipv6)
            port = int(port_hex, 16)
            state_code = fields[3].upper()
            inode = int(fields[9])
        except (ValueError, IndexError):
            continue

        # TCP's TIME_WAIT and other non-listening states are retained so a
        # requested port can distinguish "not listening" from "in use".
        state = TCP_STATES.get(state_code, state_code)
        if protocol == "udp":
            state = "UNCONN" if state_code == "07" else state
        sockets.append(SocketInfo(protocol, address, port, state, inode))
    return sockets


def read_sockets() -> tuple[list[SocketInfo], list[str]]:
    found: list[SocketInfo] = []
    errors: list[str] = []
    for name, protocol, ipv6 in (
        ("tcp", "tcp", False),
        ("tcp6", "tcp", True),
        ("udp", "udp", False),
        ("udp6", "udp", True),
    ):
        try:
            with open(f"{PROC}/net/{name}", encoding="ascii") as f:
                found.extend(parse_proc_net(f.read(), protocol, ipv6))
        except OSError as exc:
            errors.append(f"/proc/net/{name}: {exc}")
    return found, errors


def find_socket_pids(inodes: set[int]) -> tuple[dict[int, set[int]], bool]:
    """Find PIDs holding the requested socket inodes; ignore inaccessible fds."""
    owners: dict[int, set[int]] = {inode: set() for inode in inodes}
    denied = False
    try:
        proc_entries = os.scandir(PROC)
    except OSError:
        return owners, True

    with proc_entries:
        for entry in proc_entries:
            if not entry.name.isdigit():
                continue
            fd_dir = f"{PROC}/{entry.name}/fd"
            try:
                fds = os.scandir(fd_dir)
            except PermissionError:
                denied = True
                continue
            except OSError:
                continue

            with fds:
                for fd in fds:
                    try:
                        target = os.readlink(fd.path)
                    except PermissionError:
                        denied = True
                        continue
                    except OSError:
                        continue
                    if not (target.startswith("socket:[") and target.endswith("]")):
                        continue
                    try:
                        inode = int(target[8:-1])
                    except ValueError:
                        continue
                    if inode in owners:
                        owners[inode].add(int(entry.name))
    return owners, denied


def _read_text(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def read_process(pid: int) -> dict[str, Any]:
    """Read process facts from procfs. Missing details are represented as null."""
    result: dict[str, Any] = {
        "pid": pid,
        "name": None,
        "cmd": None,
        "cwd": None,
        "user": None,
        "ppid": None,
        "pgid": None,
        "started_at": None,
        "start_ticks": None,
        "process_group": None,
    }

    try:
        raw = open(f"{PROC}/{pid}/stat", encoding="utf-8").read()
        # comm is parenthesized and may itself contain spaces or parentheses.
        close = raw.rfind(")")
        if close < 0:
            return result
        result["name"] = raw[raw.find("(") + 1 : close]
        fields = raw[close + 2 :].split()  # starts at field 3 (state)
        result["ppid"] = int(fields[1])  # field 4
        result["pgid"] = int(fields[2])  # field 5
        result["start_ticks"] = int(fields[19])  # field 22
    except (OSError, ValueError, IndexError):
        pass

    try:
        with open(f"{PROC}/{pid}/cmdline", "rb") as f:
            raw_cmd = f.read()
        argv = [part.decode("utf-8", "replace") for part in raw_cmd.split(b"\0") if part]
        result["cmd"] = " ".join(argv) if argv else result["name"]
    except OSError:
        pass

    with contextlib.suppress(OSError):
        result["cwd"] = os.readlink(f"{PROC}/{pid}/cwd")

    status = _read_text(f"{PROC}/{pid}/status")
    if status:
        for line in status.splitlines():
            if line.startswith("Uid:"):
                try:
                    uid = int(line.split()[1])

                    result["user"] = pwd.getpwuid(uid).pw_name
                except (ValueError, IndexError, KeyError, ImportError):
                    result["user"] = str(uid) if "uid" in locals() else None
                break

    if result["start_ticks"] is not None:
        try:
            boot = _read_text(f"{PROC}/stat")
            btime = next(int(line.split()[1]) for line in (boot or "").splitlines() if line.startswith("btime "))
            started = btime + result["start_ticks"] / os.sysconf("SC_CLK_TCK")
            result["started_at"] = (
                dt.datetime.fromtimestamp(started, dt.timezone.utc).astimezone().isoformat(timespec="seconds")
            )
        except (StopIteration, ValueError, OSError):
            pass

    result["process_group"] = result["pgid"]
    return result


def process_chain(pid: int, limit: int = 20) -> list[dict[str, Any]]:
    chain: list[dict[str, Any]] = []
    seen: set[int] = set()
    current = pid
    for _ in range(limit):
        if current <= 0 or current in seen:
            break
        seen.add(current)
        proc = read_process(current)
        chain.append(proc)
        parent = proc.get("ppid")
        if not isinstance(parent, int) or parent == current or parent <= 0:
            break
        current = parent
    return chain


def git_info(cwd: str | None) -> dict[str, Any] | None:
    import subprocess

    if not cwd:
        return None
    try:
        root = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=1, check=True
        ).stdout.strip()
        branch = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=1,
            check=True,
        ).stdout.strip()
        commit = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=1, check=True
        ).stdout.strip()
        status = subprocess.run(
            ["git", "-C", cwd, "status", "--porcelain"], capture_output=True, text=True, timeout=1, check=True
        ).stdout.splitlines()
        return {"root": root, "branch": branch, "commit": commit, "dirty": bool(status), "status": status[:10]}
    except (OSError, subprocess.SubprocessError):
        return None


class UnixHTTPConnection(http.client.HTTPConnection):
    """Minimal HTTP connection over a Unix-domain socket."""

    def __init__(self, path: str, timeout: float = 0.5) -> None:
        super().__init__("localhost", timeout=timeout)
        self.socket_path = path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.socket_path)
        self.sock = sock


def docker_info(port: int) -> dict[str, Any]:
    from urllib.parse import quote

    path = os.environ.get("DOCKER_HOST", "")
    if path.startswith("unix://"):
        socket_path = path.removeprefix("unix://")
    else:
        socket_path = "/var/run/docker.sock"

    try:
        conn = UnixHTTPConnection(socket_path)
        conn.request("GET", "/v1.43/containers/json?all=1")
        response = conn.getresponse()
        if response.status != 200:
            return {"available": False, "reason": f"Docker API returned HTTP {response.status}"}
        containers = json.loads(response.read())
        conn.close()
    except (OSError, http.client.HTTPException, json.JSONDecodeError) as exc:
        return {"available": False, "reason": f"Docker socket unavailable: {exc}"}

    matches: list[dict[str, Any]] = []
    for container in containers:
        published = container.get("Ports") or []
        if not any(item.get("PublicPort") == port for item in published):
            continue

        container_id = container.get("Id", "")
        try:
            conn = UnixHTTPConnection(socket_path)
            conn.request("GET", "/v1.43/containers/" + quote(container_id, safe="") + "/json")
            response = conn.getresponse()
            if response.status != 200:
                continue
            detail = json.loads(response.read())
            conn.close()
        except (OSError, http.client.HTTPException, json.JSONDecodeError):
            continue

        matches.append({
            "name": (container.get("Names") or [None])[0],
            "id": container_id[:12],
            "compose_project": (detail.get("Config", {}).get("Labels") or {}).get("com.docker.compose.project"),
            "host_pid": detail.get("State", {}).get("Pid"),
            "working_dir": detail.get("Config", {}).get("WorkingDir"),
            "published_ports": published,
        })
    return {"available": True, "containers": matches}


def _docker_proxy_port(chain: list[dict[str, Any]]) -> bool:
    return any((proc.get("name") or "") in {"docker-proxy", "containerd-shim"} for proc in chain)


def build_results(sockets: list[SocketInfo], requested_port: int | None) -> tuple[list[dict[str, Any]], bool]:
    candidates = [
        item
        for item in sockets
        if (requested_port is None or item.port == requested_port)
        and (
            item.state == "LISTEN"
            or item.protocol == "udp"
            or (requested_port is not None and item.state == "TIME_WAIT")
        )
    ]
    owners, denied = find_socket_pids({item.inode for item in candidates})
    results: list[dict[str, Any]] = []

    for sock in candidates:
        pids = sorted(owners.get(sock.inode, set()))
        if not pids:
            pids = [None]
        for pid in pids:
            chain = process_chain(pid) if pid is not None else []
            proc = chain[0] if chain else None
            row: dict[str, Any] = {
                "protocol": sock.protocol,
                "address": sock.local_address,
                "port": sock.port,
                "state": sock.state,
                "inode": sock.inode,
                "pid": pid,
                "process": proc,
                "parent_chain": chain,
                "git": git_info(proc.get("cwd")) if proc else None,
                "docker": None,
                "note": None,
            }
            if proc and proc.get("name") == "systemd":
                row["note"] = (
                    "systemd owns this socket; use `systemctl list-sockets` to identify the activated service."
                )
            if _docker_proxy_port(chain):
                row["docker"] = docker_info(sock.port)
            elif pid is None:
                row["note"] = (
                    "Socket inode is not visible in host process file descriptors; "
                    "it may belong to another PID namespace or be inaccessible."
                )
            results.append(row)

    return results, denied


def _duration(started_at: str | None) -> str | None:
    if not started_at:
        return None
    try:
        started = dt.datetime.fromisoformat(started_at)
        seconds = max(0, int((dt.datetime.now(started.tzinfo) - started).total_seconds()))
    except (ValueError, TypeError):
        return None
    hours, remainder = divmod(seconds, 3600)
    minutes = remainder // 60
    if hours:
        return f"{hours}h {minutes}m ago"
    return f"{minutes}m ago"


def format_result(row: dict[str, Any]) -> str:
    process = row.get("process") or {}
    lines = [
        (
            f":{row['port']}  {row['protocol'].upper()} {row['state']}  "
            f"pid {row['pid'] if row['pid'] is not None else 'unknown'}  "
            f"{process.get('name') or 'unknown'}"
        )
    ]
    if process.get("cwd"):
        lines.append(f"  cwd      {process['cwd']}")
    if process.get("cmd"):
        lines.append(f"  cmd      {process['cmd']}")
    started = process.get("started_at")
    user = process.get("user") or "unknown"
    if started:
        lines.append(f"  user     {user}   started {started} ({_duration(started)})")
    elif process.get("user"):
        lines.append(f"  user     {user}")

    chain = row.get("parent_chain") or []
    if len(chain) > 1:
        parent = chain[1]
        lines.append(f"  parent   {parent.get('pid')}  {parent.get('cmd') or parent.get('name') or 'unknown'}")

    git = row.get("git")
    if git:
        dirty = "   ← uncommitted changes" if git["dirty"] else ""
        lines.append(f"  git      {git['root']} @ {git['commit']} (branch: {git['branch']}){dirty}")

    docker = row.get("docker")
    if docker:
        if not docker.get("available"):
            lines.append(f"  docker   {docker['reason']}")
        elif docker.get("containers"):
            for container in docker["containers"]:
                project = container.get("compose_project")
                suffix = f" (compose project: {project})" if project else ""
                lines.append(f"  docker   container {container.get('name')}{suffix}")
        else:
            lines.append("  docker   no matching published container found")

    if row.get("note"):
        lines.append(f"  note     {row['note']}")
    if row["pid"] is not None:
        lines.append(f"  kill     whyport {row['port']} --kill")
    return "\n".join(lines)


def terminate_process_group(row: dict[str, Any], timeout: float, yes: bool) -> bool:
    pid = row.get("pid")
    process = row.get("process") or {}
    pgid = process.get("pgid")
    if not isinstance(pid, int) or not isinstance(pgid, int):
        print("Cannot kill: process or process group could not be determined.", file=sys.stderr)
        return False
    if pid == 1 or pgid == 1:
        print("Refusing to signal PID 1 or its process group.", file=sys.stderr)
        return False
    if pgid == os.getpgrp():
        print(
            "Refusing to signal the current terminal process group; start the target in its own process group first.",
            file=sys.stderr,
        )
        return False

    if not yes:
        try:
            answer = input(f"Send SIGTERM to process group {pgid} (owner PID {pid})? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in {"y", "yes"}:
            print("Cancelled.")
            return False

    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        print(f"Process group {pgid} no longer exists.")
        return True
    except PermissionError:
        print(f"Permission denied; try: sudo whyport {row['port']} --kill", file=sys.stderr)
        return False

    deadline = time.monotonic() + max(timeout, 0)
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            print(f"Process group {pgid} exited.")
            return True
        except PermissionError:
            break
        time.sleep(0.1)

    try:
        os.killpg(pgid, signal.SIGKILL)
        print(f"Process group {pgid} did not exit in time; sent SIGKILL.")
        return True
    except ProcessLookupError:
        print(f"Process group {pgid} exited.")
        return True
    except PermissionError:
        print(f"Permission denied; try: sudo whyport {row['port']} --kill", file=sys.stderr)
        return False


def main() -> int:
    import subprocess

    parser = argparse.ArgumentParser(prog="whyport", description="Show what owns a local port, and why.")
    parser.add_argument("port", nargs="?", type=int, help="port number (1–65535)")
    parser.add_argument("--all", action="store_true", help="show all listening/bound ports")
    parser.add_argument("--json", action="store_true", help="emit stable JSON")
    parser.add_argument("--kill", action="store_true", help="terminate the owning process group")
    parser.add_argument("--yes", action="store_true", help="skip the --kill confirmation")
    parser.add_argument("--timeout", type=float, default=5.0, help="seconds before SIGKILL (default: 5)")
    parser.add_argument("--watch", action="store_true", help="refresh when the owning PID changes")
    args = parser.parse_args()

    if args.port is not None and not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    if args.port is None and not args.all:
        parser.error("provide a port or use --all")
    if args.all and args.port is not None:
        parser.error("use either a port or --all, not both")
    if args.kill and (args.port is None or args.all or args.watch):
        parser.error("--kill requires one port and cannot be combined with --all or --watch")
    if args.yes and not args.kill:
        parser.error("--yes is only valid with --kill")
    if args.timeout < 0:
        parser.error("--timeout cannot be negative")

    while True:
        sockets, proc_errors = read_sockets()
        results, denied = build_results(sockets, args.port)
        if args.port is not None:
            # TIME_WAIT is diagnostic, not a listening owner.
            listeners = [r for r in results if r["state"] == "LISTEN" or r["protocol"] == "udp"]
        else:
            listeners = results

        if args.watch:
            owners = tuple(sorted({r["pid"] for r in listeners if r["pid"] is not None}))
            if owners != getattr(main, "_last_owners", None):
                main._last_owners = owners
                print(f"\n[{dt.datetime.now().astimezone().isoformat(timespec='seconds')}]")
                if listeners:
                    print("\n\n".join(format_result(row) for row in listeners), flush=True)
                else:
                    print(f"No listener found on port {args.port}.", flush=True)
            time.sleep(1)
            continue

        if args.json:
            print(json.dumps({"version": 1, "results": listeners}, indent=2, sort_keys=True))
        elif listeners:
            print("\n\n".join(format_result(row) for row in listeners))
        elif args.port is not None:
            time_wait = [r for r in results if r["state"] == "TIME_WAIT"]
            if time_wait:
                print(f":{args.port} has TIME_WAIT sockets, but no listening process.")
            else:
                print(f"No listener found on port {args.port}.")
        else:
            print("No listening or bound ports found.")

        if args.kill:
            targets = [row for row in listeners if row["pid"] is not None]
            if not targets:
                print("No owning process could be identified; nothing to kill.", file=sys.stderr)
                return 2 if denied else 1
            groups: set[int] = set()
            ok = True
            for row in targets:
                pgid = (row.get("process") or {}).get("pgid")
                if isinstance(pgid, int) and pgid in groups:
                    continue
                if isinstance(pgid, int):
                    groups.add(pgid)
                ok = terminate_process_group(row, args.timeout, args.yes) and ok
            return 0 if ok else 2

        if listeners:
            return 0
        if denied:
            print("Some /proc file descriptors were inaccessible; try running with sudo.", file=sys.stderr)
            return 2
        if proc_errors and not sockets:
            # Best-effort fallback for environments where procfs is unavailable.
            try:
                completed = subprocess.run(["ss", "-H", "-ltnp"], capture_output=True, text=True, timeout=1, check=True)
                print(completed.stdout, end="")
                return 0 if completed.stdout.strip() else 1
            except (OSError, subprocess.SubprocessError):
                print("Could not read procfs or run `ss`.", file=sys.stderr)
                return 2
        return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
