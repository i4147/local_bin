#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: netscan.py (prog "lan-scan") tracks LAN devices in SQLite.

PURPOSE & SCOPE
- Implement a single-file Python 3.11+ CLI that inventories devices on directly connected
  networks: it reads the kernel neighbor table (and optionally runs nmap host discovery on a
  user-supplied subnet that must exactly match a local interface subnet), records devices,
  sightings, and events (new device / hostname change / departed) into a SQLite store, and
  offers subcommands to scan once, watch on an interval, list devices, and diff/alert events.
- Safety invariants: never port-scans (nmap is invoked only with -sn -n for host discovery);
  refuses active discovery unless the requested subnet exactly matches a subnet assigned to
  a local interface; refuses networks larger than 65,536 addresses; no raw sockets.
- Shebang "#!/data/data/com.termux/files/usr/bin/env python" (Linux/Termux).
- Stdlib only: argparse, contextlib, datetime as dt, ipaddress, json, os, pathlib.Path, re,
  shutil, signal, socket, sqlite3, subprocess, sys, time, typing Any; "from __future__
  import annotations".

STORAGE
- default_store() -> Path: $XDG_DATA_HOME/lan-scan/history.db when XDG_DATA_HOME is set,
  else Path.home()/.local/share/lan-scan/history.db.
- open_db(path: Path) -> sqlite3.Connection: mkdir parents; connect; row_factory =
  sqlite3.Row; PRAGMA journal_mode=WAL; executescript creating (IF NOT EXISTS):
  - devices(mac TEXT PRIMARY KEY, first_seen REAL NOT NULL, last_seen REAL NOT NULL,
    current_ip TEXT, hostname TEXT, names_json TEXT NOT NULL DEFAULT '[]', vendor TEXT,
    status TEXT NOT NULL DEFAULT 'present')
  - runs(id INTEGER PRIMARY KEY AUTOINCREMENT, observed_at REAL NOT NULL, active_discovery
    INTEGER NOT NULL DEFAULT 0)
  - sightings(run_id INTEGER NOT NULL, mac TEXT NOT NULL, ips_json TEXT NOT NULL,
    hostname TEXT, PRIMARY KEY (run_id, mac), FOREIGN KEY (run_id) REFERENCES runs(id))
  - events(id INTEGER PRIMARY KEY AUTOINCREMENT, observed_at REAL NOT NULL, kind TEXT NOT
    NULL, mac TEXT NOT NULL, ip TEXT, detail TEXT)
  - indexes events_time_idx ON events(observed_at) and sightings_run_idx ON
    sightings(run_id).

PUBLIC INTERFACE (exact)
- def default_store() -> Path.
- def open_db(path: Path) -> sqlite3.Connection.
- def run_command(args: list[str], timeout: int = 20) -> subprocess.CompletedProcess[str]:
  subprocess.run(args, text=True, capture_output=True, timeout=timeout, check=False).
- def local_networks() -> list[ipaddress._BaseNetwork]: run "ip -j -4 address show" then
  "-6" (skip non-zero exits and JSON parse failures); for each interface addr_info entry
  take "local" and "prefixlen" (skip when either missing) and append
  ipaddress.ip_interface(f"{local}/{prefixlen}").network, suppressing ValueError. Returns
  [] when the ip binary is absent.
- def validate_local_subnet(value: str) -> ipaddress._BaseNetwork: ip_network(value,
  strict=False); ValueError raises SystemExit(f"Invalid subnet {value!r}: {exc}"); when
  the network is not in local_networks() raise SystemExit with the exact message
  "Refusing active discovery of {requested}: it must exactly match a subnet assigned to a
  local interface. This tool is intended for networks you own or are authorized to
  inventory." (single string, three sentences).
- def parse_neighbors() -> list[dict[str, str]]: run "ip -j -4 neigh show" then "-6";
  per row take lladdr (lowercased) and dst; state is the space-joined list (or str of the
  value); skip rows without mac/ip, states FAILED or INCOMPLETE (case-insensitive), and
  macs not fullmatching r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}"; dedupe by (mac, ip); return
  list of {"mac", "ip"}. When the ip binary is missing print "warning: `ip` command not
  found; no neighbors available" to stderr and return [].
- def lease_hostnames() -> dict[str, str]: read /var/lib/misc/dnsmasq.leases and
  /var/lib/dnsmasq/dnsmasq.leases (errors="replace", OSError skipped); dnsmasq line
  format "expiry mac ip hostname client-id" needs >= 4 fields; hostname must be non-empty
  and not "*"; accept when int(expiry) == 0 or > time.time(), or when the expiry is not an
  integer; map ip -> hostname.
- def read_oui(path: Path | None) -> dict[str, str]: None -> {}; read the IEEE oui.txt
  style file (errors="replace"); lines matching
  r"\s*([0-9A-Fa-f]{2}[-:][0-9A-Fa-f]{2}[-:][0-9A-Fa-f]{2})\s+\(hex\)\s+(.+?)\s*$" map
  the separator-stripped, uppercased 6-hex prefix to the vendor name. Unreadable file
  prints "warning: cannot read OUI file {path}: {exc}" to stderr and returns {}.
- def vendor_for(mac: str, oui: dict[str, str]) -> str | None: oui lookup by
  mac.replace(":", "")[:6].upper().
- def hostname_for(ip: str, leases: dict[str, str]) -> str | None: lease table first;
  else socket.gethostbyaddr(ip)[0].rstrip("."), returned only when non-empty and not
  equal to the ip; (OSError, socket.herror) -> None.
- def nmap_discovery(network) -> None: without nmap print "warning: nmap is not
  installed; using the existing neighbor table only" to stderr and return; networks with
  num_addresses > 65536 raise SystemExit("Refusing active discovery of networks larger
  than 65,536 addresses."); else run [nmap, "-sn", "-n", "-oG", "-", str(network)] with
  timeout 300; TimeoutExpired raises SystemExit("nmap host discovery timed out.");
  non-zero exit raises SystemExit(f"nmap host discovery failed: {stderr.strip()}").
- def add_event(db, when: float, kind: str, mac: str, ip: str | None, detail: str |
  None = None) -> None: INSERT INTO events.
- def likely_randomized_duplicate(db, hostname: str | None, vendor: str | None,
  now: float) -> bool: False unless both hostname and vendor exist; True when any device
  row has first_seen >= now - 86400 with the same hostname and vendor (LIMIT 1 probe).
- def scan_once(db, subnet: str | None, oui_path: Path | None) -> None: see semantics.
- def parse_duration(value: str) -> float: argparse type; fullmatch of
  r"\s*(\d+(?:\.\d+)?)\s*([smhd])\s*" on the lowercased value; multipliers s=1, m=60,
  h=3600, d=86400; no match -> argparse.ArgumentTypeError("use a duration such as 15m,
  7d, or 2h"); non-positive result -> argparse.ArgumentTypeError("duration must be
  greater than zero").
- def format_time(epoch: float) -> str:
  dt.datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds").
- def cmd_devices(db) -> None, def cmd_diff(db, since: float, only: str | None = None)
  -> None, def cmd_watch(db, interval: float, subnet: str | None, oui_path: Path | None,
  store: Path) -> None, def make_parser() -> argparse.ArgumentParser, def main() -> int.

SCAN SEMANTICS (scan_once)
- active = subnet is not None; validate the subnet and run nmap_discovery when given.
- Observations from parse_neighbors(); leases; OUI vendors; now = time.time(). Group by
  MAC: unique ip list and unique hostname list (hostname_for per ip).
- When active, fetch the latest run with active_discovery = 1 and its sighting MAC set
  (previous_macs) for departure detection.
- INSERT a runs row (now, int(active)) and use its rowid.
- Per MAC: ips/names sorted; current_ip = first ip; hostname = first name; vendor lookup.
  New MAC: INSERT devices(mac, first_seen=now, last_seen=now, current_ip, hostname,
  names_json=json.dumps(names), vendor, status 'present'); emit event kind "new_device"
  (detail = hostname) unless likely_randomized_duplicate says a same hostname+vendor
  device appeared in the last 24h. Known MAC: when both old and new hostnames exist and
  differ, emit "hostname_changed" with detail "{old} -> {hostname}"; UPDATE devices SET
  last_seen, current_ip, hostname = hostname or old hostname, names_json =
  json.dumps(sorted(old names union new names)), vendor = COALESCE(new, vendor),
  status = 'present'. Always INSERT a sightings row (run_id, mac, json.dumps(ips),
  hostname).
- Departures (only when this run is active AND a previous active run exists): for each
  previous MAC absent now, when status is not already 'departed', set status='departed'
  and emit event "departed" with the device's current_ip and detail "Not present in the
  latest active discovery".
- Commit; print "Observed {n} device(s) using active host discovery." (active) or
  "Observed {n} device(s) from the neighbor table." (passive); in passive mode also
  print "Note: neighbor-table observations may be incomplete; use --local-subnet for
  bounded active discovery and departure tracking."

REPORT COMMANDS
- devices: SELECT mac, current_ip, hostname, vendor, first_seen, last_seen, status FROM
  devices ORDER BY status, current_ip, mac. Empty -> "No devices recorded yet." Header
  line uses fixed widths: STATUS 10, IP 39, MAC 17, HOSTNAME 25, then VENDOR. Each row
  prints status/ip-or-dash/mac/hostname-or-dash (all clipped to their widths) and vendor
  or dash, followed by "  first_seen={format_time} last_seen={format_time}".
- diff (and alert): cutoff = time.time() - since; --on maps "new-device" ->
  "new_device", "departed" -> "departed", "changed-hostname" -> "hostname_changed";
  SELECT * FROM events WHERE observed_at >= cutoff (AND kind = selected) ORDER BY
  observed_at, id. Empty -> "No matching events." Rows print
  "{format_time(observed_at)}  {label}: {ip or '-'} {mac}{detail}" where label is
  "new device" / "departed" / "hostname changed" (raw kind otherwise) and detail is
  " {chr(0x2014)} {detail}" when present (chr(0x2014) is an em dash).
- watch: single-instance lock at store path plus suffix ".lock" (e.g. history.db.lock)
  created with os.open(O_CREAT | O_EXCL | O_WRONLY, 0o600); FileExistsError raises
  SystemExit(f"Watch lock exists: {lock_path} (is another watcher running?)"); write the
  pid. Install SIGINT/SIGTERM handlers that set a stopping flag; loop: scan_once
  (SystemExit from a scan prints "scan error: {exc}" to stderr and continues), then sleep
  until interval elapsed in slices of at most 1 second so signals stop promptly; on exit
  restore the previous handlers and unlink the lock (OSError suppressed).

CLI SURFACE (make_parser)
- prog="lan-scan"; description states that the tool tracks LAN devices, that active
  discovery requires --local-subnet to exactly match a local interface subnet, that this
  avoids scanning networks you do not own or administer, and that no port scanning is
  performed. Subparsers dest="command", required=True.
- Every subcommand shares: --store (type=Path, default=default_store()) and --oui-file
  (type=Path, help "optional local IEEE oui.txt file for vendor lookups").
- scan (help "record one observation"): --local-subnet (help "optional directly
  connected subnet for nmap host discovery").
- watch (help "repeat scans until interrupted"): --interval (type=parse_duration,
  default=parse_duration("15m")) and --local-subnet (no help text).
- devices (help "show the device inventory").
- diff (help "show recorded events since a duration ago"): --since
  (type=parse_duration, default=parse_duration("7d")).
- alert (help "print matching events; does not execute commands"): --since
  (type=parse_duration, default=parse_duration("1h")) and --on
  (choices ("new-device", "departed", "changed-hostname"), default "new-device").
- main(): parse, open_db(args.store), dispatch by command (alert reuses cmd_diff with
  args.on), always db.close() in finally; return 0. Guard:
  raise SystemExit(main()).

EDGE CASES & ERROR HANDLING
- Missing ip/nmap binaries degrade gracefully (warnings, passive data only). Bad JSON
  from ip is skipped. Subprocess timeout on ip commands is an unhandled
  subprocess.TimeoutExpired propagating as a traceback (default 20s); nmap has its own
  300s timeout with a clean SystemExit.
- Invalid subnet or non-local subnet aborts via SystemExit (exit code 1, message on
  stderr). Watch-lock contention aborts with a clear message.
- Departed detection only between two consecutive active runs; passive runs never mark
  departures. Duplicate (mac, ip) neighbor rows deduplicated.
- DNS reverse lookups failing (herror/OSError) are silent; lease files unreadable are
  skipped; OUI file unreadable warns and yields no vendors.

NON-FUNCTIONAL
- No packets are sent by anything except the optional nmap host discovery; neighbor and
  lease data are read-only. SQLite in WAL mode; events table indexed by time.
- Watcher is signal-safe (prompt shutdown, lock removed in finally, handlers restored).
- Deterministic ordering: sightings per run, events ordered by (observed_at, id),
  devices by (status, current_ip, mac)."""

from __future__ import annotations
import argparse
import contextlib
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
    db.executescript("""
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
        """)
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
                with contextlib.suppress(ValueError):
                    networks.append(ipaddress.ip_interface(f"{local}/{prefixlen}").network)
    return networks


def validate_local_subnet(value: str) -> ipaddress._BaseNetwork:
    try:
        requested = ipaddress.ip_network(value, strict=False)
    except ValueError as exc:
        msg = f"Invalid subnet {value!r}: {exc}"
        raise SystemExit(msg) from exc

    if requested not in local_networks():
        msg = (
            f"Refusing active discovery of {requested}: it must exactly match "
            "a subnet assigned to a local interface. This tool is intended "
            "for networks you own or are authorized to inventory."
        )
        raise SystemExit(msg)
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
    candidates = [Path("/var/lib/misc/dnsmasq.leases"), Path("/var/lib/dnsmasq/dnsmasq.leases")]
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
        match = re.match(r"\s*([0-9A-Fa-f]{2}[-:][0-9A-Fa-f]{2}[-:][0-9A-Fa-f]{2})\s+\(hex\)\s+(.+?)\s*$", line)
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
        print("warning: nmap is not installed; using the existing neighbor table only", file=sys.stderr)
        return

    # Keep an accidental large sweep bounded.
    if network.num_addresses > 65536:
        msg = "Refusing active discovery of networks larger than 65,536 addresses."
        raise SystemExit(msg)

    try:
        result = run_command([nmap, "-sn", "-n", "-oG", "-", str(network)], timeout=300)
    except subprocess.TimeoutExpired:
        msg = "nmap host discovery timed out."
        raise SystemExit(msg) from None

    if result.returncode:
        msg = f"nmap host discovery failed: {result.stderr.strip()}"
        raise SystemExit(msg)


def add_event(
    db: sqlite3.Connection, when: float, kind: str, mac: str, ip: str | None, detail: str | None = None
) -> None:
    db.execute(
        "INSERT INTO events(observed_at, kind, mac, ip, detail) VALUES (?, ?, ?, ?, ?)", (when, kind, mac, ip, detail)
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


def scan_once(db: sqlite3.Connection, subnet: str | None, oui_path: Path | None) -> None:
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
                row["mac"] for row in db.execute("SELECT mac FROM sightings WHERE run_id = ?", (previous_run["id"],))
            }

    cursor = db.execute("INSERT INTO runs(observed_at, active_discovery) VALUES (?, ?)", (now, int(active)))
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
                add_event(db, now, "hostname_changed", mac, current_ip, f"{old['hostname']} -> {hostname}")
            db.execute(
                """UPDATE devices
                   SET last_seen = ?, current_ip = ?, hostname = ?,
                       names_json = ?, vendor = COALESCE(?, vendor), status = 'present'
                   WHERE mac = ?""",
                (now, current_ip, hostname or old["hostname"], json.dumps(sorted(old_names | new_names)), vendor, mac),
            )

        db.execute(
            "INSERT INTO sightings(run_id, mac, ips_json, hostname) VALUES (?, ?, ?, ?)",
            (run_id, mac, json.dumps(ips), hostname),
        )

    # Departures are only inferred when this and the prior comparison run used
    # active discovery. Passive neighbor tables are incomplete by nature.
    if active and previous_run:
        for missing_mac in previous_macs - set(grouped):
            row = db.execute("SELECT current_ip, status FROM devices WHERE mac = ?", (missing_mac,)).fetchone()
            if row and row["status"] != "departed":
                db.execute("UPDATE devices SET status = 'departed' WHERE mac = ?", (missing_mac,))
                add_event(
                    db, now, "departed", missing_mac, row["current_ip"], "Not present in the latest active discovery"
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
        msg = "use a duration such as 15m, 7d, or 2h"
        raise argparse.ArgumentTypeError(msg)
    amount = float(match.group(1))
    multiplier = {"s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2)]
    seconds = amount * multiplier
    if seconds <= 0:
        msg = "duration must be greater than zero"
        raise argparse.ArgumentTypeError(msg)
    return seconds


def format_time(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds")


def cmd_devices(db: sqlite3.Connection) -> None:
    rows = db.execute("""SELECT mac, current_ip, hostname, vendor, first_seen, last_seen, status
           FROM devices ORDER BY status, current_ip, mac""").fetchall()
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
    kinds = {"new-device": "new_device", "departed": "departed", "changed-hostname": "hostname_changed"}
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
        label = {"new_device": "new device", "departed": "departed", "hostname_changed": "hostname changed"}.get(
            row["kind"], row["kind"]
        )
        detail = f" — {row['detail']}" if row["detail"] else ""
        print(f"{format_time(row['observed_at'])}  {label}: {row['ip'] or '-'} {row['mac']}{detail}")


def cmd_watch(db: sqlite3.Connection, interval: float, subnet: str | None, oui_path: Path | None, store: Path) -> None:
    lock_path = store.with_suffix(store.suffix + ".lock")
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        msg = f"Watch lock exists: {lock_path} (is another watcher running?)"
        raise SystemExit(msg)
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
        with contextlib.suppress(OSError):
            lock_path.unlink()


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
        command.add_argument("--oui-file", type=Path, help="optional local IEEE oui.txt file for vendor lookups")

    scan = sub.add_parser("scan", help="record one observation")
    common(scan)
    scan.add_argument("--local-subnet", help="optional directly connected subnet for nmap host discovery")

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
    alert.add_argument("--on", choices=("new-device", "departed", "changed-hostname"), default="new-device")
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
