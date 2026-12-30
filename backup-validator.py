#!/data/data/com.termux/files/usr/bin/env python

"""
Restore-drill MVP.
Requires Python 3.11+; optional Ed25519 support uses cryptography.

"""

from __future__ import annotations
import argparse
import contextlib
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import fcntl
from fnmatch import translate
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import random
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time
from typing import TYPE_CHECKING, Any, TextIO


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


class DrillError(RuntimeError):
    pass


@dataclass
class Item:
    path: str
    size: int
    mtime: float | None = None
    sha256: str | None = None


def norm_path(value: str) -> str:
    """Normalize an archive/source path to a safe, leading-slash path."""
    value = value.replace("\\", "/")
    parts = [p for p in value.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        msg = f"Unsafe path contains '..': {value!r}"
        raise DrillError(msg)
    return "/" + "/".join(parts)


def disk_path(root: Path, source_path: str) -> Path:
    """Map a normalized source path into a destination without allowing escape."""

    rel = PurePosixPath(norm_path(source_path).lstrip("/"))
    out = root.joinpath(*rel.parts)
    if not out.resolve().is_relative_to(root.resolve()):
        msg = f"Path escapes destination: {source_path!r}"
        raise DrillError(msg)
    return out


def sha256_stream(stream: Any) -> str:

    digest = hashlib.sha256()
    while chunk := stream.read(1024 * 1024):
        digest.update(chunk)
    return digest.hexdigest()


def sha256_file(path: Path) -> str:
    with path.open("rb") as f:
        return sha256_stream(f)


def run_process(
    argv: list[str],
    *,
    timeout: float,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    stdout: Any = subprocess.PIPE,
) -> subprocess.CompletedProcess:
    """Run a command in its own process group and kill the group on timeout."""

    try:
        proc = subprocess.Popen(argv, stdout=stdout, stderr=subprocess.PIPE, env=env, cwd=cwd, start_new_session=True)
    except FileNotFoundError as e:
        msg = f"Required executable not found: {argv[0]}"
        raise DrillError(msg) from e

    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        msg = f"Command timed out after {timeout:g}s: {argv[0]}"
        raise DrillError(msg)

    if proc.returncode:
        message = (err or b"").decode(errors="replace").strip()
        raise DrillError(
            f"Command failed ({proc.returncode}): {shlex.join(argv)}" + (f"\n{message}" if message else "")
        )
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def nice_prefix() -> list[str]:
    """Apply best-effort low-priority scheduling where the platform supports it."""

    prefix: list[str] = []
    if shutil.which("nice"):
        prefix += ["nice", "-n", "10"]
    if shutil.which("ionice"):
        prefix += ["ionice", "-c", "2", "-n", "7"]
    return prefix


def source_env(source: dict[str, Any]) -> dict[str, str]:

    env = os.environ.copy()
    password_file = source.get("password_file")
    if password_file:
        path = Path(os.path.expanduser(str(password_file)))
        if not path.is_file():
            msg = f"Password file does not exist: {path}"
            raise DrillError(msg)
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            msg = f"Password file must be mode 0600 or stricter: {path} (currently {mode:04o})"
            raise DrillError(msg)
        # RESTIC_PASSWORD_FILE is also understood by restic. Other adapters
        # can use the file through their own environment conventions.
        env["RESTIC_PASSWORD_FILE"] = str(path)
        env["BORG_PASSCOMMAND"] = f"cat {shlex.quote(str(path))}"
    password_command = source.get("password_command")
    if password_command:
        # Deliberately execute as argv, not through a shell.
        argv = password_command if isinstance(password_command, list) else shlex.split(password_command)
        result = run_process(list(map(str, argv)), timeout=30)
        password = result.stdout.decode().rstrip("\r\n")
        env["RESTIC_PASSWORD"] = password
        env["BORG_PASSPHRASE"] = password
    return env


class Adapter:
    def __init__(self, source: dict[str, Any], timeout: float) -> None:
        self.source = source
        self.timeout = timeout
        self.env = source_env(source)

    def inventory(self) -> tuple[list[Item], str | None]:
        raise NotImplementedError

    def hash_path(self, path: str) -> str:
        raise NotImplementedError

    def restore(self, paths: list[str], dest: Path) -> None:
        raise NotImplementedError


class DirAdapter(Adapter):
    def __init__(self, source: dict[str, Any], timeout: float) -> None:

        super().__init__(source, timeout)
        self.root = Path(os.path.expanduser(str(source["root"]))).resolve()

    def inventory(self) -> tuple[list[Item], str | None]:
        if not self.root.is_dir():
            msg = f"Directory source does not exist: {self.root}"
            raise DrillError(msg)
        result = []
        for path in _scandir_glob(self.root, "*", recursive=True):
            if path.is_file() and not path.is_symlink():
                rel = path.relative_to(self.root).as_posix()
                st = path.stat()
                result.append(Item(norm_path(rel), st.st_size, st.st_mtime))
        return result, None

    def hash_path(self, path: str) -> str:

        file = self.root.joinpath(*PurePosixPath(norm_path(path).lstrip("/")).parts)
        if not file.is_file():
            msg = f"File missing from source: {path}"
            raise DrillError(msg)
        return sha256_file(file)

    def restore(self, paths: list[str], dest: Path) -> None:

        for path in paths:
            src = self.root.joinpath(*PurePosixPath(norm_path(path).lstrip("/")).parts)
            if not src.is_file():
                msg = f"File missing from source: {path}"
                raise DrillError(msg)
            target = disk_path(dest, path)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)


class TarAdapter(Adapter):
    def __init__(self, source: dict[str, Any], timeout: float) -> None:

        super().__init__(source, timeout)
        self.archive = Path(os.path.expanduser(str(source["archive"]))).resolve()

    def inventory(self) -> tuple[list[Item], str | None]:

        import tarfile

        result = []
        with tarfile.open(self.archive, "r:*") as archive:
            for member in archive.getmembers():
                if member.isfile():
                    result.append(Item(norm_path(member.name), member.size, member.mtime))
        return result, None

    def hash_path(self, path: str) -> str:

        import tarfile

        wanted = norm_path(path)
        with tarfile.open(self.archive, "r:*") as archive:
            member = next((m for m in archive.getmembers() if m.isfile() and norm_path(m.name) == wanted), None)
            if member is None:
                msg = f"File missing from tar archive: {path}"
                raise DrillError(msg)
            stream = archive.extractfile(member)
            if stream is None:
                msg = f"Could not read tar member: {path}"
                raise DrillError(msg)
            with stream:
                return sha256_stream(stream)

    def restore(self, paths: list[str], dest: Path) -> None:

        import tarfile

        wanted = {norm_path(p) for p in paths}
        with tarfile.open(self.archive, "r:*") as archive:
            found: set[str] = set()
            for member in archive.getmembers():
                if not member.isfile() or norm_path(member.name) not in wanted:
                    continue
                path = norm_path(member.name)
                target = disk_path(dest, path)
                target.parent.mkdir(parents=True, exist_ok=True)
                stream = archive.extractfile(member)
                if stream is None:
                    msg = f"Could not read tar member: {path}"
                    raise DrillError(msg)
                with stream, target.open("wb") as out:
                    shutil.copyfileobj(stream, out)
                os.utime(target, (member.mtime, member.mtime))
                found.add(path)
            missing = wanted - found
            if missing:
                msg = f"Files missing from tar archive: {sorted(missing)}"
                raise DrillError(msg)


class ResticAdapter(Adapter):
    def __init__(self, source: dict[str, Any], timeout: float) -> None:
        super().__init__(source, timeout)
        self.repo = str(source["repo"])
        self.snapshot = str(source.get("snapshot", "latest"))
        self.restic = str(source.get("executable", "restic"))

    def _run(self, args: list[str], *, stdout: Any = subprocess.PIPE) -> subprocess.CompletedProcess:
        return run_process(
            nice_prefix() + [self.restic, "-r", self.repo, *args], timeout=self.timeout, env=self.env, stdout=stdout
        )

    def _snapshot_id(self) -> str:

        if self.snapshot != "latest":
            return self.snapshot
        result = self._run(["snapshots", "--json"])
        try:
            snapshots = json.loads(result.stdout)
            if not snapshots:
                msg = "No restic snapshots found"
                raise DrillError(msg)
            return str(max(snapshots, key=lambda x: x.get("time", ""))["id"])
        except (ValueError, KeyError, TypeError) as e:
            msg = "Could not determine latest restic snapshot"
            raise DrillError(msg) from e

    def inventory(self) -> tuple[list[Item], str | None]:

        snapshot = self._snapshot_id()
        result = self._run(["ls", "--json", snapshot])
        nodes = []
        # Restic's --json output is newline-delimited objects. Accept both
        # single-object and array forms to tolerate version differences.
        for line in result.stdout.decode(errors="replace").splitlines():
            try:
                value = json.loads(line)
            except ValueError:
                continue
            nodes.extend(value if isinstance(value, list) else [value])

        items = []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            if node.get("struct_type") not in (None, "node"):
                continue
            if node.get("type") not in ("file", "regular"):
                continue
            path = node.get("path") or node.get("name")
            if not path:
                continue
            items.append(Item(norm_path(str(path)), int(node.get("size", 0)), _parse_time(node.get("mtime"))))
        if not items:
            msg = "No files parsed from `restic ls --json`; check restic version/output"
            raise DrillError(msg)
        return items, snapshot

    def hash_path(self, path: str) -> str:

        result = self._run(["dump", self._snapshot_id(), norm_path(path)])

        return sha256_stream(io.BytesIO(result.stdout))

    def restore(self, paths: list[str], dest: Path) -> None:
        args = ["restore", self._snapshot_id(), "--target", str(dest)]
        for path in paths:
            args += ["--include", norm_path(path)]
        self._run(args)


class BorgAdapter(Adapter):
    def __init__(self, source: dict[str, Any], timeout: float) -> None:
        super().__init__(source, timeout)
        self.repo = str(source["repo"])
        self.archive = str(source["archive"])
        self.borg = str(source.get("executable", "borg"))
        self.archive_ref = f"{self.repo}::{self.archive}"

    def _run(self, args: list[str], *, cwd: Path | None = None, stdout: Any = subprocess.PIPE):
        return run_process(
            nice_prefix() + [self.borg, *args], timeout=self.timeout, env=self.env, cwd=cwd, stdout=stdout
        )

    def inventory(self) -> tuple[list[Item], str | None]:

        result = self._run(["list", "--json-lines", self.archive_ref])
        items = []
        for line in result.stdout.decode(errors="replace").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("type") not in (None, "f", "file"):
                continue
            name = row.get("path") or row.get("name")
            if name:
                items.append(Item(norm_path(str(name)), int(row.get("size", 0)), _parse_time(row.get("mtime"))))
        if not items:
            msg = "No files parsed from `borg list --json-lines`"
            raise DrillError(msg)
        return items, self.archive

    def hash_path(self, path: str) -> str:

        result = self._run(["extract", "--stdout", self.archive_ref, norm_path(path).lstrip("/")])

        return sha256_stream(io.BytesIO(result.stdout))

    def restore(self, paths: list[str], dest: Path) -> None:
        self._run(["extract", self.archive_ref, *[norm_path(p).lstrip("/") for p in paths]], cwd=dest)


class RcloneAdapter(Adapter):
    def __init__(self, source: dict[str, Any], timeout: float) -> None:
        super().__init__(source, timeout)
        self.remote = str(source["remote"])
        self.rclone = str(source.get("executable", "rclone"))

    def _run(self, args: list[str], *, stdout: Any = subprocess.PIPE):
        return run_process(nice_prefix() + [self.rclone, *args], timeout=self.timeout, env=self.env, stdout=stdout)

    def inventory(self) -> tuple[list[Item], str | None]:

        result = self._run(["lsjson", "-R", "--hash", self.remote])
        try:
            rows = json.loads(result.stdout)
        except ValueError as e:
            msg = "Could not parse rclone lsjson output"
            raise DrillError(msg) from e
        items = [
            Item(norm_path(str(row["Path"])), int(row.get("Size", 0)), _parse_time(row.get("ModTime")))
            for row in rows
            if row.get("IsDir") is False
        ]
        return items, None

    def hash_path(self, path: str) -> str:

        result = self._run(["cat", self.remote.rstrip("/") + "/" + norm_path(path).lstrip("/")])
        return sha256_stream(io.BytesIO(result.stdout))

    def restore(self, paths: list[str], dest: Path) -> None:
        for path in paths:
            remote_file = self.remote.rstrip("/") + "/" + norm_path(path).lstrip("/")
            target = disk_path(dest, path)
            target.parent.mkdir(parents=True, exist_ok=True)
            self._run(["copyto", remote_file, str(target)])


class CommandAdapter(Adapter):
    """Custom restore command plus a JSON inventory file.

    Config fields:
      inventory_file = "/path/to/inventory.json"  # array of {path,size,mtime,sha256?}
      restore_command = ["my-restore", "--dest", "{dest}", "--paths", "{paths}"]
    Each "{paths}" token expands into multiple argv items; no shell is used.
    """

    def inventory(self) -> tuple[list[Item], str | None]:

        path = Path(os.path.expanduser(str(self.source["inventory_file"])))
        data = json.loads(path.read_text())
        rows = data.get("files", data) if isinstance(data, dict) else data
        return [Item(**row) for row in rows], data.get("snapshot") if isinstance(data, dict) else None

    def hash_path(self, path: str) -> str:
        rows, _ = self.inventory()
        item = next((x for x in rows if norm_path(x.path) == norm_path(path)), None)
        if not item or not item.sha256:
            msg = f"Command inventory needs sha256 for {path}"
            raise DrillError(msg)
        return item.sha256

    def restore(self, paths: list[str], dest: Path) -> None:
        template = self.source.get("restore_command")
        if not isinstance(template, list) or not template:
            msg = "command source requires restore_command as an argv list"
            raise DrillError(msg)
        argv: list[str] = []
        for token in map(str, template):
            if token == "{paths}":
                argv.extend(paths)
            else:
                argv.append(token.replace("{dest}", str(dest)).replace("{source}", str(self.source.get("name", ""))))
        run_process(nice_prefix() + argv, timeout=self.timeout, env=self.env)


ADAPTERS: dict[str, Any] = {
    "dir": DirAdapter,
    "tar": TarAdapter,
    "restic": ResticAdapter,
    "borg": BorgAdapter,
    "rclone": RcloneAdapter,
    "command": CommandAdapter,
}


def _parse_time(value: Any) -> float | None:

    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (ValueError, OverflowError):
        return None


def make_adapter(source: dict[str, Any], timeout: float) -> Adapter:
    kind = str(source.get("kind", "")).lower()
    if kind not in ADAPTERS:
        msg = f"Unsupported source kind: {kind!r}"
        raise DrillError(msg)
    return ADAPTERS[kind](source, timeout)


def read_config(path: Path) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:

    import tomllib

    try:
        raw = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as e:
        msg = f"Could not read config {path}: {e}"
        raise DrillError(msg) from e
    sources = {x["name"]: x for x in raw.get("source", [])}
    drills = {x["name"]: x for x in raw.get("drill", [])}
    if not sources:
        msg = "Config must define at least one [[source]]"
        raise DrillError(msg)
    if not drills:
        msg = "Config must define at least one [[drill]]"
        raise DrillError(msg)
    return sources, drills


def selected_by_prefix(path: str, prefixes: list[str]) -> bool:
    if not prefixes:
        return True
    path = norm_path(path)
    return any(path == norm_path(p) or path.startswith(norm_path(p).rstrip("/") + "/") for p in prefixes)


def choose_sample(items: list[Item], spec: dict[str, Any] | None, seed: int | None = None) -> list[Item]:

    spec = spec or {}
    files = max(0, int(spec.get("files", 25)))
    strategy = str(spec.get("strategy", "largest+random")).lower()
    rng = random.Random(seed)
    if files == 0 or not items:
        return []
    by_path = {x.path: x for x in items}
    chosen: dict[str, Item] = {}

    if strategy in ("all", "all-files"):
        return items[:files]

    # The policy intentionally divides the requested sample between the
    # largest files, random files, and newest files.
    largest_n = min(int(spec.get("largest", max(1, files * 2 // 5))), files)
    newest_n = min(int(spec.get("newest", max(0, files // 5))), files - largest_n)
    largest = sorted(items, key=lambda x: x.size, reverse=True)
    for item in largest[:largest_n]:
        chosen[item.path] = item

    remaining = [x for x in items if x.path not in chosen]
    newest = sorted((x for x in remaining if x.mtime is not None), key=lambda x: x.mtime or 0, reverse=True)
    for item in newest[:newest_n]:
        chosen[item.path] = item

    remaining = [x for x in remaining if x.path not in chosen]
    slots = max(0, files - len(chosen))
    for item in rng.sample(remaining, min(slots, len(remaining))):
        chosen[item.path] = item
    return list(chosen.values())


def acquire_lock(key: str) -> TextIO:
    """Lock drills sharing the same repo/source for the life of this process."""

    lock_dir = Path.home() / ".cache" / "backup-validator" / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / (hashlib.sha256(key.encode()).hexdigest() + ".lock")
    handle = lock_path.open("w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as e:
        handle.close()
        msg = f"Another drill is already running for source {key!r}"
        raise DrillError(msg) from e
    return handle


def inventory_path(source_name: str, config: Path) -> Path:
    return config.parent / ".backup-validator" / "inventory" / f"{source_name}.json"


def write_inventory(adapter: Adapter, source_name: str, output: Path) -> dict[str, Any]:

    items, snapshot = adapter.inventory()
    for item in items:
        item.sha256 = adapter.hash_path(item.path)
    data = {
        "format": "backup-validator-inventory-v1",
        "source": source_name,
        "snapshot": snapshot,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "files": [asdict(x) for x in items],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    return data


def sign_manifest(report: dict[str, Any], key_path: Path) -> dict[str, Any]:

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    try:
        pass
    except ImportError as e:
        msg = "Signing requires: pip install cryptography"
        raise DrillError(msg) from e

    key_data = key_path.read_bytes()
    try:
        key = serialization.load_pem_private_key(key_data, password=None)
    except ValueError:
        raw = key_data.strip()
        if len(raw) != 32:
            try:
                raw = bytes.fromhex(raw.decode())
            except (ValueError, UnicodeDecodeError) as e:
                msg = "Signing key must be PEM or a 32-byte raw/hex Ed25519 key"
                raise DrillError(msg) from e
        if len(raw) != 32:
            msg = "Raw Ed25519 private key must be exactly 32 bytes"
            raise DrillError(msg)
        key = Ed25519PrivateKey.from_private_bytes(raw)

    if not isinstance(key, Ed25519PrivateKey):
        msg = "Signing key is not an Ed25519 private key"
        raise DrillError(msg)
    payload = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    report["signature"] = {
        "algorithm": "Ed25519",
        "manifest_sha256": hashlib.sha256(payload).hexdigest(),
        "signature_b64": __import__("base64").b64encode(key.sign(payload)).decode(),
    }
    return report


def do_drill(
    drill: dict[str, Any], source: dict[str, Any], config_path: Path, *, json_output: bool, sign_key: Path | None
) -> dict[str, Any]:

    import tempfile

    limit = float(drill.get("max_minutes", 30)) * 60
    adapter = make_adapter(source, limit)
    source_key = str(source.get("repo") or source.get("archive") or source.get("root") or source["name"])
    lock = acquire_lock(source_key)
    start = time.monotonic()
    work = Path(tempfile.mkdtemp(prefix=f"backup-validator-{drill['name']}-"))
    dest_template = str(drill.get("to", str(work / "restore")))
    dest = Path(dest_template.replace("{date}", datetime.now().strftime("%Y%m%d"))).expanduser()
    if not dest.is_absolute():
        dest = (config_path.parent / dest).resolve()

    result: dict[str, Any] = {
        "format": "backup-validator-report-v1",
        "drill": drill["name"],
        "source": source["name"],
        "source_kind": source.get("kind"),
        "started_at": datetime.now(timezone.utc).isoformat(),
        "status": "failed",
        "files_selected": 0,
        "files_verified": 0,
        "bytes_verified": 0,
        "verification": drill.get("verify", ["exists", "sha256", "path"]),
        "files": [],
    }

    try:
        all_items, snapshot = adapter.inventory()
        candidates = [x for x in all_items if selected_by_prefix(x.path, drill.get("paths", []))]
        if not candidates:
            msg = "No files in source matched the drill paths"
            raise DrillError(msg)
        sample = choose_sample(candidates, drill.get("sample"))
        if not sample:
            msg = "Sample selection returned no files"
            raise DrillError(msg)

        result["snapshot"] = snapshot
        result["files_selected"] = len(sample)
        result["files_in_scope"] = len(candidates)
        result["sample_strategy"] = (drill.get("sample") or {}).get("strategy", "largest+random")
        result["files"] = []

        dest.mkdir(parents=True, exist_ok=True)
        adapter.restore([x.path for x in sample], dest)

        checks = set(drill.get("verify", ["exists", "sha256", "path"]))
        mtime_tolerance = float(drill.get("mtime_tolerance_seconds", 300))
        for item in sample:
            target = disk_path(dest, item.path)
            row: dict[str, Any] = {
                "path": item.path,
                "size_expected": item.size,
                "size_restored": target.stat().st_size if target.is_file() else None,
                "checks": {},
            }
            if "exists" in checks:
                row["checks"]["exists"] = target.is_file()
            if "path" in checks:
                row["checks"]["path"] = target.is_file() and target.resolve().is_relative_to(dest.resolve())
            if target.is_file() and "sha256" in checks:
                expected = adapter.hash_path(item.path)
                actual = sha256_file(target)
                row["sha256_expected"] = expected
                row["sha256_restored"] = actual
                row["checks"]["sha256"] = expected == actual
            if target.is_file() and "size" in checks:
                row["checks"]["size"] = target.stat().st_size == item.size
            if target.is_file() and "mtime" in checks:
                if item.mtime is None:
                    row["checks"]["mtime"] = None
                else:
                    row["mtime_delta_seconds"] = abs(target.stat().st_mtime - item.mtime)
                    row["checks"]["mtime"] = row["mtime_delta_seconds"] <= mtime_tolerance

            passed = all(value is True for value in row["checks"].values() if value is not None)
            row["passed"] = passed
            result["files"].append(row)
            if passed:
                result["files_verified"] += 1
                result["bytes_verified"] += int(row["size_restored"] or 0)

        result["status"] = "passed" if result["files_verified"] == result["files_selected"] else "failed"
        result["summary"] = (
            f"{result['files_verified']} of {result['files_in_scope']} files verified "
            f"({result['sample_strategy']} sample)"
        )
    except Exception as e:
        result["error"] = str(e)
        result["status"] = "failed"
    finally:
        result["duration_seconds"] = round(time.monotonic() - start, 3)
        result["finished_at"] = datetime.now(timezone.utc).isoformat()
        # Restore output and temporary workspace are always removed. The report
        # remains the evidence artifact; configure a separate report path to retain it.
        try:
            shutil.rmtree(dest, ignore_errors=True)
        finally:
            shutil.rmtree(work, ignore_errors=True)
            lock.close()

    if sign_key:
        result = sign_manifest(result, sign_key)
    return result


def main() -> int:

    parser = argparse.ArgumentParser(prog="backup-validator")
    sub = parser.add_subparsers(dest="command", required=True)

    drill_p = sub.add_parser("drill", help="run one or all restore drills")
    drill_p.add_argument("name", nargs="?", help="drill name; omit to run all")
    drill_p.add_argument("-c", "--config", type=Path, default=Path("backup-validator.toml"))
    drill_p.add_argument("-j", "--json", action="store_true", help="emit JSON")
    drill_p.add_argument("-s", "--sign", type=Path, help="Ed25519 private key (PEM or raw 32-byte key)")
    drill_p.add_argument("-r", "--report", type=Path, help="write JSON report to this path")

    inv_p = sub.add_parser("inventory", help="write a source inventory with SHA-256 hashes")
    inv_p.add_argument("-f", "--from", dest="source_name", required=True)
    inv_p.add_argument("-C", "--config", type=Path, default=Path("backup-validator.toml"))
    inv_p.add_argument("-o", "--output", type=Path)

    args = parser.parse_args()
    try:
        config_path = args.config.expanduser().resolve()
        sources, drills = read_config(config_path)

        if args.command == "inventory":
            if args.source_name not in sources:
                msg = f"Unknown source: {args.source_name}"
                raise DrillError(msg)
            source = sources[args.source_name]
            adapter = make_adapter(source, 3600)
            output = args.output or inventory_path(args.source_name, config_path)
            data = write_inventory(adapter, args.source_name, output)
            print(
                json.dumps(
                    {
                        "source": args.source_name,
                        "snapshot": data["snapshot"],
                        "files": len(data["files"]),
                        "inventory": str(output),
                    },
                    indent=2,
                )
            )
            return 0

        selected = list(drills.values()) if not args.name else [drills[args.name]] if args.name in drills else []
        if not selected:
            msg = f"Unknown drill: {args.name}"
            raise DrillError(msg)
        reports = []
        for drill in selected:
            source_name = drill.get("from")
            if source_name not in sources:
                msg = f"Drill {drill['name']} references unknown source {source_name!r}"
                raise DrillError(msg)
            report = do_drill(drill, sources[source_name], config_path, json_output=args.json, sign_key=args.sign)
            reports.append(report)
            if args.report and len(selected) == 1:
                args.report.parent.mkdir(parents=True, exist_ok=True)
                args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
            if args.json:
                print(json.dumps(report, indent=2, sort_keys=True))
            else:
                print(f"{report['drill']}: {report['status']} — {report.get('summary', report.get('error'))}")
                print(f"  Duration: {report['duration_seconds']}s; report: {args.report or '(stdout only)'}")
        return 0 if all(r["status"] == "passed" for r in reports) else 1

    except (DrillError, KeyError, OSError, ValueError) as e:
        print(f"backup-validator: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
