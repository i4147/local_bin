#!/data/data/com.termux/files/usr/bin/env python

"""Show which local process owns a port, and where that process came from.

Linux-only, Python 3.11+, standard library only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import http.client
import ipaddress
import json
import os
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote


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

    try:
        result["cwd"] = os.readlink(f"{PROC}/{pid}/cwd")
    except OSError:
        pass

    status = _read_text(f"{PROC}/{pid}/status")
    if status:
        for line in status.splitlines():
            if line.startswith("Uid:"):
                try:
                    uid = int(line.split()[1])
                    import pwd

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
    if not cwd:
        return None
    try:
        root = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=1,
            check=True,
        ).stdout.strip()
        branch = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=1,
            check=True,
        ).stdout.strip()
        commit = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=1,
            check=True,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "-C", cwd, "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=1,
            check=True,
        ).stdout.splitlines()
        return {
            "root": root,
            "branch": branch,
            "commit": commit,
            "dirty": bool(status),
            "status": status[:10],
        }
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
            conn.request(
                "GET",
                "/v1.43/containers/" + quote(container_id, safe="") + "/json",
            )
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


def build_results(
    sockets: list[SocketInfo],
    requested_port: int | None,
) -> tuple[list[dict[str, Any]], bool]:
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
        f":{row['port']}  {row['protocol'].upper()} {row['state']}  "
        f"pid {row['pid'] if row['pid'] is not None else 'unknown'}  "
        f"{process.get('name') or 'unknown'}"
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
    parser = argparse.ArgumentParser(
        prog="whyport",
        description="Show what owns a local port, and why.",
    )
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
            print(
                "Some /proc file descriptors were inaccessible; try running with sudo.",
                file=sys.stderr,
            )
            return 2
        if proc_errors and not sockets:
            # Best-effort fallback for environments where procfs is unavailable.
            try:
                completed = subprocess.run(
                    ["ss", "-H", "-ltnp"],
                    capture_output=True,
                    text=True,
                    timeout=1,
                    check=True,
                )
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
