#!/data/data/com.termux/files/usr/bin/env python
"""Track devices observed on a directly connected local network.

Examples:
  python lan_scan.py scan
  python lan_scan.py scan --local-subnet 192.168.1.0/24
  python lan_scan.py watch --interval 15m --local-subnet 192.168.1.0/24
  python lan_scan.py diff --since 7d
  python lan_scan.py devices
  python lan_scan.py alert --since 1h --on new-device

Active discovery is limited to a subnet that exactly matches an address
range assigned to a local interface. This is a lightweight inventory tool,
not a port scanner; it never probes ports or uses raw sockets.
"""

from __future__ import annotations
import argparse
import datetime as dt
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from typing import Any


def default_store() -> Path:
    base = os.environ.get("XDG_DATA_HOME")
    if base:
        return Path(base) / "lan-scan" / "history.db"
    return Path.home() / ".local" / "share" / "lan-scan" / "history.db"


def open_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS devices (
            mac TEXT PRIMARY KEY,
            first_seen REAL NOT NULL,
            last_seen REAL NOT NULL,
            current_ip TEXT,
            hostname TEXT,
            names_json TEXT NOT NULL DEFAULT '[]',
            vendor TEXT,
            status TEXT NOT NULL DEFAULT 'present'
        );

        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            observed_at REAL NOT NULL,
            active_discovery INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS sightings (
            run_id INTEGER NOT NULL,
            mac TEXT NOT NULL,
            ips_json TEXT NOT NULL,
            hostname TEXT,
            PRIMARY KEY (run_id, mac),
            FOREIGN KEY (run_id) REFERENCES runs(id)
        );

        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            observed_at REAL NOT NULL,
            kind TEXT NOT NULL,
            mac TEXT NOT NULL,
            ip TEXT,
            detail TEXT
        );

        CREATE INDEX IF NOT EXISTS events_time_idx ON events(observed_at);
        CREATE INDEX IF NOT EXISTS sightings_run_idx ON sightings(run_id);
        """
    )
    return db


def run_command(args: list[str], timeout: int = 20) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, text=True, capture_output=True, timeout=timeout, check=False)


def local_networks() -> list[ipaddress._BaseNetwork]:
    """Get directly assigned interface networks from `ip` JSON output."""
    ip_bin = shutil.which("ip")
    if not ip_bin:
        return []

    networks = []
    for family in ("-4", "-6"):
        result = run_command([ip_bin, "-j", family, "address", "show"])
        if result.returncode:
            continue
        try:
            interfaces = json.loads(result.stdout)
        except json.JSONDecodeError:
            continue
        for interface in interfaces:
            for address in interface.get("addr_info", []):
                local = address.get("local")
                prefixlen = address.get("prefixlen")
                if local is None or prefixlen is None:
                    continue
                try:
                    networks.append(ipaddress.ip_interface(f"{local}/{prefixlen}").network)
                except ValueError:
                    pass
    return networks


def validate_local_subnet(value: str) -> ipaddress._BaseNetwork:
    try:
        requested = ipaddress.ip_network(value, strict=False)
    except ValueError as exc:
        raise SystemExit(f"Invalid subnet {value!r}: {exc}") from exc

    if requested not in local_networks():
        raise SystemExit(
            f"Refusing active discovery of {requested}: it must exactly match "
            "a subnet assigned to a local interface. This tool is intended "
            "for networks you own or are authorized to inventory."
        )
    return requested


def parse_neighbors() -> list[dict[str, str]]:
    """Read IPv4 and IPv6 neighbors; no packets are sent by this function."""
    ip_bin = shutil.which("ip")
    if not ip_bin:
        print("warning: `ip` command not found; no neighbors available", file=sys.stderr)
        return []

    found: dict[tuple[str, str], dict[str, str]] = {}
    for family in ("-4", "-6"):
        result = run_command([ip_bin, "-j", family, "neigh", "show"])
        if result.returncode:
            continue
        try:
            rows = json.loads(result.stdout)
        except json.JSONDecodeError:
            continue

        for row in rows:
            mac = (row.get("lladdr") or "").lower()
            ip = row.get("dst") or ""
            state = " ".join(row.get("state", [])) if isinstance(row.get("state"), list) else str(row.get("state", ""))
            if not mac or not ip or state.upper() in {"FAILED", "INCOMPLETE"}:
                continue
            if not re.fullmatch(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}", mac):
                continue
            key = (mac, ip)
            found[key] = {"mac": mac, "ip": ip}
    return list(found.values())


def lease_hostnames() -> dict[str, str]:
    """Read common dnsmasq lease files as hostname hints, not sightings."""
    candidates = [
        Path("/var/lib/misc/dnsmasq.leases"),
        Path("/var/lib/dnsmasq/dnsmasq.leases"),
    ]
    result: dict[str, str] = {}
    for path in candidates:
        try:
            lines = path.read_text(errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            # dnsmasq format: expiry mac ip hostname client-id
            if len(fields) < 4:
                continue
            expiry, _mac, ip, hostname = fields[:4]
            if hostname != "*" and hostname:
                try:
                    if int(expiry) == 0 or int(expiry) > time.time():
                        result[ip] = hostname
                except ValueError:
                    result[ip] = hostname
    return result


def read_oui(path: Path | None) -> dict[str, str]:
    """Read a locally supplied IEEE oui.txt-style file, if available."""
    if not path:
        return {}
    vendors: dict[str, str] = {}
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError as exc:
        print(f"warning: cannot read OUI file {path}: {exc}", file=sys.stderr)
        return {}

    for line in lines:
        match = re.match(
            r"\s*([0-9A-Fa-f]{2}[-:][0-9A-Fa-f]{2}[-:][0-9A-Fa-f]{2})\s+\(hex\)\s+(.+?)\s*$",
            line,
        )
        if match:
            prefix = re.sub(r"[:-]", "", match.group(1)).upper()
            vendors[prefix] = match.group(2).strip()
    return vendors


def vendor_for(mac: str, oui: dict[str, str]) -> str | None:
    return oui.get(mac.replace(":", "")[:6].upper())


def hostname_for(ip: str, leases: dict[str, str]) -> str | None:
    if ip in leases:
        return leases[ip]
    try:
        name = socket.gethostbyaddr(ip)[0].rstrip(".")
        return name if name and name != ip else None
    except (OSError, socket.herror):
        return None


def nmap_discovery(network: ipaddress._BaseNetwork) -> None:
    """Ask nmap for host discovery only; do not request port scans."""
    nmap = shutil.which("nmap")
    if not nmap:
        print(
            "warning: nmap is not installed; using the existing neighbor table only",
            file=sys.stderr,
        )
        return

    # Keep an accidental large sweep bounded.
    if network.num_addresses > 65536:
        raise SystemExit("Refusing active discovery of networks larger than 65,536 addresses.")

    try:
        result = run_command(
            [nmap, "-sn", "-n", "-oG", "-", str(network)],
            timeout=300,
        )
    except subprocess.TimeoutExpired:
        raise SystemExit("nmap host discovery timed out.") from None

    if result.returncode:
        raise SystemExit(f"nmap host discovery failed: {result.stderr.strip()}")


def add_event(
    db: sqlite3.Connection,
    when: float,
    kind: str,
    mac: str,
    ip: str | None,
    detail: str | None = None,
) -> None:
    db.execute(
        "INSERT INTO events(observed_at, kind, mac, ip, detail) VALUES (?, ?, ?, ?, ?)",
        (when, kind, mac, ip, detail),
    )


def likely_randomized_duplicate(db: sqlite3.Connection, hostname: str | None, vendor: str | None, now: float) -> bool:
    """Avoid repeated new-device alerts for a matching name/vendor seen in 24h."""
    if not hostname or not vendor:
        return False
    row = db.execute(
        """SELECT 1 FROM devices
           WHERE first_seen >= ? AND hostname = ? AND vendor = ?
           LIMIT 1""",
        (now - 24 * 60 * 60, hostname, vendor),
    ).fetchone()
    return row is not None


def scan_once(
    db: sqlite3.Connection,
    subnet: str | None,
    oui_path: Path | None,
) -> None:
    active = subnet is not None
    network = validate_local_subnet(subnet) if subnet else None
    if network:
        nmap_discovery(network)

    observations = parse_neighbors()
    leases = lease_hostnames()
    oui = read_oui(oui_path)
    now = time.time()

    # Aggregate multiple IPs for one MAC into one inventory record.
    grouped: dict[str, dict[str, Any]] = {}
    for observation in observations:
        mac, ip = observation["mac"], observation["ip"]
        group = grouped.setdefault(mac, {"ips": [], "names": []})
        if ip not in group["ips"]:
            group["ips"].append(ip)
        hostname = hostname_for(ip, leases)
        if hostname and hostname not in group["names"]:
            group["names"].append(hostname)

    previous_run = None
    previous_macs: set[str] = set()
    if active:
        previous_run = db.execute("SELECT id FROM runs WHERE active_discovery = 1 ORDER BY id DESC LIMIT 1").fetchone()
        if previous_run:
            previous_macs = {
                row["mac"]
                for row in db.execute(
                    "SELECT mac FROM sightings WHERE run_id = ?",
                    (previous_run["id"],),
                )
            }

    cursor = db.execute(
        "INSERT INTO runs(observed_at, active_discovery) VALUES (?, ?)",
        (now, int(active)),
    )
    run_id = cursor.lastrowid

    for mac, group in grouped.items():
        ips = sorted(group["ips"])
        names = sorted(group["names"])
        current_ip = ips[0] if ips else None
        hostname = names[0] if names else None
        vendor = vendor_for(mac, oui)

        old = db.execute("SELECT * FROM devices WHERE mac = ?", (mac,)).fetchone()
        if old is None:
            db.execute(
                """INSERT INTO devices
                   (mac, first_seen, last_seen, current_ip, hostname, names_json, vendor, status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'present')""",
                (mac, now, now, current_ip, hostname, json.dumps(names), vendor),
            )
            if not likely_randomized_duplicate(db, hostname, vendor, now):
                add_event(db, now, "new_device", mac, current_ip, hostname)
        else:
            old_names = set(json.loads(old["names_json"] or "[]"))
            new_names = set(names)
            if hostname and old["hostname"] and hostname != old["hostname"]:
                add_event(
                    db,
                    now,
                    "hostname_changed",
                    mac,
                    current_ip,
                    f"{old['hostname']} -> {hostname}",
                )
            db.execute(
                """UPDATE devices
                   SET last_seen = ?, current_ip = ?, hostname = ?,
                       names_json = ?, vendor = COALESCE(?, vendor), status = 'present'
                   WHERE mac = ?""",
                (
                    now,
                    current_ip,
                    hostname or old["hostname"],
                    json.dumps(sorted(old_names | new_names)),
                    vendor,
                    mac,
                ),
            )

        db.execute(
            "INSERT INTO sightings(run_id, mac, ips_json, hostname) VALUES (?, ?, ?, ?)",
            (run_id, mac, json.dumps(ips), hostname),
        )

    # Departures are only inferred when this and the prior comparison run used
    # active discovery. Passive neighbor tables are incomplete by nature.
    if active and previous_run:
        for missing_mac in previous_macs - set(grouped):
            row = db.execute(
                "SELECT current_ip, status FROM devices WHERE mac = ?",
                (missing_mac,),
            ).fetchone()
            if row and row["status"] != "departed":
                db.execute(
                    "UPDATE devices SET status = 'departed' WHERE mac = ?",
                    (missing_mac,),
                )
                add_event(
                    db,
                    now,
                    "departed",
                    missing_mac,
                    row["current_ip"],
                    "Not present in the latest active discovery",
                )

    db.commit()
    print(
        f"Observed {len(grouped)} device(s)"
        + (" using active host discovery." if active else " from the neighbor table.")
    )
    if not active:
        print(
            "Note: neighbor-table observations may be incomplete; use "
            "--local-subnet for bounded active discovery and departure tracking."
        )


def parse_duration(value: str) -> float:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd])\s*", value.lower())
    if not match:
        raise argparse.ArgumentTypeError("use a duration such as 15m, 7d, or 2h")
    amount = float(match.group(1))
    multiplier = {"s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2)]
    seconds = amount * multiplier
    if seconds <= 0:
        raise argparse.ArgumentTypeError("duration must be greater than zero")
    return seconds


def format_time(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds")


def cmd_devices(db: sqlite3.Connection) -> None:
    rows = db.execute(
        """SELECT mac, current_ip, hostname, vendor, first_seen, last_seen, status
           FROM devices ORDER BY status, current_ip, mac"""
    ).fetchall()
    if not rows:
        print("No devices recorded yet.")
        return

    print(f"{'STATUS':10} {'IP':39} {'MAC':17} {'HOSTNAME':25} VENDOR")
    for row in rows:
        print(
            f"{row['status'][:10]:10} "
            f"{(row['current_ip'] or '-')[:39]:39} "
            f"{row['mac']:17} "
            f"{(row['hostname'] or '-')[:25]:25} "
            f"{row['vendor'] or '-'}"
        )
        print(f"  first_seen={format_time(row['first_seen'])} last_seen={format_time(row['last_seen'])}")


def cmd_diff(db: sqlite3.Connection, since: float, only: str | None = None) -> None:
    cutoff = time.time() - since
    kinds = {
        "new-device": "new_device",
        "departed": "departed",
        "changed-hostname": "hostname_changed",
    }
    selected = kinds.get(only) if only else None
    query = "SELECT * FROM events WHERE observed_at >= ?"
    params: list[Any] = [cutoff]
    if selected:
        query += " AND kind = ?"
        params.append(selected)
    query += " ORDER BY observed_at, id"
    rows = db.execute(query, params).fetchall()

    if not rows:
        print("No matching events.")
        return
    for row in rows:
        label = {
            "new_device": "new device",
            "departed": "departed",
            "hostname_changed": "hostname changed",
        }.get(row["kind"], row["kind"])
        detail = f" — {row['detail']}" if row["detail"] else ""
        print(f"{format_time(row['observed_at'])}  {label}: {row['ip'] or '-'} {row['mac']}{detail}")


def cmd_watch(
    db: sqlite3.Connection,
    interval: float,
    subnet: str | None,
    oui_path: Path | None,
    store: Path,
) -> None:
    lock_path = store.with_suffix(store.suffix + ".lock")
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise SystemExit(f"Watch lock exists: {lock_path} (is another watcher running?)")
    os.write(fd, f"{os.getpid()}\n".encode())
    os.close(fd)

    stopping = False

    def stop(_signum: int, _frame: Any) -> None:
        nonlocal stopping
        stopping = True

    old_int = signal.signal(signal.SIGINT, stop)
    old_term = signal.signal(signal.SIGTERM, stop)
    try:
        while not stopping:
            try:
                scan_once(db, subnet, oui_path)
            except SystemExit as exc:
                print(f"scan error: {exc}", file=sys.stderr)
            # Sleep in short increments so signals stop the watcher promptly.
            end = time.monotonic() + interval
            while not stopping and time.monotonic() < end:
                time.sleep(min(1, end - time.monotonic()))
    finally:
        signal.signal(signal.SIGINT, old_int)
        signal.signal(signal.SIGTERM, old_term)
        try:
            lock_path.unlink()
        except OSError:
            pass


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lan-scan",
        description=(
            "Track devices observed on your LAN. Active discovery is allowed "
            "only when --local-subnet exactly matches a subnet assigned to a "
            "local interface; this avoids scanning networks you do not own "
            "or administer. No port scanning is performed."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def common(command: argparse.ArgumentParser) -> None:
        command.add_argument("--store", type=Path, default=default_store())
        command.add_argument(
            "--oui-file",
            type=Path,
            help="optional local IEEE oui.txt file for vendor lookups",
        )

    scan = sub.add_parser("scan", help="record one observation")
    common(scan)
    scan.add_argument(
        "--local-subnet",
        help="optional directly connected subnet for nmap host discovery",
    )

    watch = sub.add_parser("watch", help="repeat scans until interrupted")
    common(watch)
    watch.add_argument("--interval", type=parse_duration, default=parse_duration("15m"))
    watch.add_argument("--local-subnet")
    devices = sub.add_parser("devices", help="show the device inventory")
    common(devices)

    diff = sub.add_parser("diff", help="show recorded events since a duration ago")
    common(diff)
    diff.add_argument("--since", type=parse_duration, default=parse_duration("7d"))

    alert = sub.add_parser("alert", help="print matching events; does not execute commands")
    common(alert)
    alert.add_argument("--since", type=parse_duration, default=parse_duration("1h"))
    alert.add_argument(
        "--on",
        choices=("new-device", "departed", "changed-hostname"),
        default="new-device",
    )
    return parser


def main() -> int:
    args = make_parser().parse_args()
    db = open_db(args.store)
    try:
        if args.command == "scan":
            scan_once(db, args.local_subnet, args.oui_file)
        elif args.command == "watch":
            cmd_watch(db, args.interval, args.local_subnet, args.oui_file, args.store)
        elif args.command == "devices":
            cmd_devices(db)
        elif args.command == "diff":
            cmd_diff(db, args.since)
        elif args.command == "alert":
            cmd_diff(db, args.since, args.on)
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
