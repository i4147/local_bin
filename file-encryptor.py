#!/data/data/com.termux/files/usr/bin/env python

"""
file-encryptor: file-encryption operations and auditing helpers.

Commands: secret-share split|recover age-rotate age-rollback
encfs-audit

Secret-share format (version 1) -------------------------------- A
share file consists of:

8 bytes magic: b"FESHARE\\0" 4 bytes unsigned big-endian JSON header
length N bytes UTF-8 JSON header, encoded with sorted keys and no
extra spaces S bytes share payload (one GF(256) polynomial evaluation
per secret byte) 32 bytes SHA-256(header_bytes || payload)

The JSON header contains: format, version, threshold, total, index,
secret_length, secret_sha256

GF(256) uses the AES irreducible polynomial x^8 + x^4 + x^3 + x + 1
(0x11b).
The per-share checksum detects accidental damage; it is not an
authentication mechanism.
The secret digest lets recovery detect an incorrect reconstruction,
but it can enable guessing attacks against low-entropy secrets.
Use this command for randomly generated recovery keys, not passwords
or other low-entropy data.
Keep shares private and in separate locations.

Age rotation ------------ The command processes files ending in .age,
decrypts and re-encrypts each with the age CLI, and verifies the new
ciphertext by decrypting it and comparing plaintext hashes.
It saves original ciphertexts and a manifest in a new
.age-rotate-backup-* directory under the target directory.
This is not a substitute for an independent backup.

Encfs audit ----------- Entropy and magic-byte checks are only
heuristics.
The optional key-backup index is an operator-maintained JSON file of
the form: {"files": {"relative/path/file.age":
"vault://backup/reference"}} A candidate is marked AT_RISK if it has
no non-empty entry in this index.
The tool cannot verify that a listed backup exists or corresponds to
the key.

"""

from __future__ import annotations
import argparse
import contextlib
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import stat
import struct
import sys
import time
from typing import Any


SHARE_MAGIC: bytes = b"FESHARE\x00"
SHARE_VERSION: int = 1
MAX_HEADER_SIZE: int = 16 * 1024
CHECKSUM_SIZE: int = 32


class AppError(Exception):
    """Expected, user-facing application error."""


def sha256_file(path: Path) -> str:

    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write(path: Path, data: bytes, *, force: bool = False, mode: int | None = None) -> None:
    """Write bytes atomically; refuse to replace an existing path unless forced."""

    import tempfile

    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not force:
        msg = f"Refusing to overwrite existing file: {path}"
        raise AppError(msg)

    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        if mode is not None:
            os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if path.exists() and not force:
            msg = f"Refusing to overwrite existing file: {path}"
            raise AppError(msg)
        os.replace(temp_path, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.close(fd)
        temp_path.unlink(missing_ok=True)
        raise


# ---- Shamir secret sharing over GF(256) ------------------------------------


def gf_mul(a: int, b: int) -> int:
    result = 0
    while b:
        if b & 1:
            result ^= a
        b >>= 1
        a <<= 1
        if a & 0x100:
            a ^= 0x11B
    return result


def gf_pow(value: int, exponent: int) -> int:
    result = 1
    while exponent:
        if exponent & 1:
            result = gf_mul(result, value)
        value = gf_mul(value, value)
        exponent >>= 1
    return result


def gf_div(a: int, b: int) -> int:
    if b == 0:
        msg = "Invalid share set: division by zero in GF(256)"
        raise AppError(msg)
    return gf_mul(a, gf_pow(b, 254))


def make_share_payload(secret: bytes, threshold: int, index: int) -> bytes:
    """Evaluate an independently sampled degree-(threshold-1) polynomial per byte."""

    import secrets

    coefficients = secrets.token_bytes(len(secret) * (threshold - 1))
    output = bytearray(len(secret))
    offset = 0

    for pos, secret_byte in enumerate(secret):
        value = secret_byte
        power = index
        for _ in range(threshold - 1):
            value ^= gf_mul(coefficients[offset], power)
            offset += 1
            power = gf_mul(power, index)
        output[pos] = value

    return bytes(output)


def encode_share(header: dict[str, Any], payload: bytes) -> bytes:

    header_bytes = json.dumps(header, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    if len(header_bytes) > MAX_HEADER_SIZE:
        msg = "Share header is unexpectedly large"
        raise AppError(msg)
    body = SHARE_MAGIC + struct.pack(">I", len(header_bytes)) + header_bytes + payload
    return body + hashlib.sha256(header_bytes + payload).digest()


def decode_share(path: Path) -> tuple[dict[str, Any], bytes]:

    import secrets

    try:
        raw = path.read_bytes()
    except OSError as exc:
        msg = f"Cannot read share {path}: {exc}"
        raise AppError(msg) from exc

    minimum = len(SHARE_MAGIC) + 4 + CHECKSUM_SIZE
    if len(raw) < minimum or not raw.startswith(SHARE_MAGIC):
        msg = f"Not a file-encryptor share: {path}"
        raise AppError(msg)

    offset = len(SHARE_MAGIC)
    header_length = struct.unpack(">I", raw[offset : offset + 4])[0]
    offset += 4
    if not 1 <= header_length <= MAX_HEADER_SIZE:
        msg = f"Invalid share header length: {path}"
        raise AppError(msg)

    end_header = offset + header_length
    if end_header + CHECKSUM_SIZE > len(raw):
        msg = f"Truncated share file: {path}"
        raise AppError(msg)

    header_bytes = raw[offset:end_header]
    payload = raw[end_header:-CHECKSUM_SIZE]
    checksum = raw[-CHECKSUM_SIZE:]

    if not secrets.compare_digest(hashlib.sha256(header_bytes + payload).digest(), checksum):
        msg = f"Share checksum mismatch (corrupt or modified file): {path}"
        raise AppError(msg)

    try:
        header = json.loads(header_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        msg = f"Invalid share header: {path}"
        raise AppError(msg) from exc

    required = {"format", "version", "threshold", "total", "index", "secret_length", "secret_sha256"}
    if not isinstance(header, dict) or set(header) != required:
        msg = f"Unexpected share header fields: {path}"
        raise AppError(msg)
    if header["format"] != "file-encryptor-secret-share":
        msg = f"Unsupported share format: {path}"
        raise AppError(msg)
    if header["version"] != SHARE_VERSION:
        msg = f"Unsupported share version: {header['version']}"
        raise AppError(msg)
    if not all(type(header[key]) is int for key in ("threshold", "total", "index", "secret_length")):
        msg = f"Invalid numeric share metadata: {path}"
        raise AppError(msg)
    if not (2 <= header["threshold"] <= header["total"] <= 255):
        msg = f"Invalid threshold or share count: {path}"
        raise AppError(msg)
    if not 1 <= header["index"] <= header["total"]:
        msg = f"Invalid share index: {path}"
        raise AppError(msg)
    if header["secret_length"] != len(payload):
        msg = f"Share payload length mismatch: {path}"
        raise AppError(msg)
    if not isinstance(header["secret_sha256"], str) or len(header["secret_sha256"]) != 64:
        msg = f"Invalid secret digest in share header: {path}"
        raise AppError(msg)

    return header, payload


def command_secret_split(args: argparse.Namespace) -> None:

    source = Path(args.input)
    if not source.is_file():
        msg = f"Input is not a regular file: {source}"
        raise AppError(msg)

    secret = source.read_bytes()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    targets = [
        out_dir / f"{source.name}.share-{index:02d}-of-{args.shares:02d}.feshare" for index in range(1, args.shares + 1)
    ]
    if not args.force:
        existing = [str(path) for path in targets if path.exists()]
        if existing:
            raise AppError("Refusing to overwrite: " + ", ".join(existing))

    digest = hashlib.sha256(secret).hexdigest()
    created: list[Path] = []
    try:
        for index, target in enumerate(targets, start=1):
            header = {
                "format": "file-encryptor-secret-share",
                "version": SHARE_VERSION,
                "threshold": args.threshold,
                "total": args.shares,
                "index": index,
                "secret_length": len(secret),
                "secret_sha256": digest,
            }
            atomic_write(
                target,
                encode_share(header, make_share_payload(secret, args.threshold, index)),
                force=args.force,
                mode=stat.S_IRUSR | stat.S_IWUSR,
            )
            created.append(target)
    except Exception:
        # Avoid leaving a partial set behind when this invocation created it.
        if not args.force:
            for path in created:
                path.unlink(missing_ok=True)
        raise

    print(f"Created {args.shares} shares; any {args.threshold} can recover the input.")
    for path in targets:
        print(path)


def command_secret_recover(args: argparse.Namespace) -> None:

    if len(args.shares) < 2:
        msg = "Provide at least two share files"
        raise AppError(msg)

    decoded = [decode_share(Path(path)) for path in args.shares]
    headers = [item[0] for item in decoded]
    reference = headers[0]
    for header in headers[1:]:
        for key in ("format", "version", "threshold", "total", "secret_length", "secret_sha256"):
            if header[key] != reference[key]:
                msg = "Shares do not belong to the same set"
                raise AppError(msg)

    indices = [header["index"] for header in headers]
    if len(indices) != len(set(indices)):
        msg = "Duplicate share index supplied"
        raise AppError(msg)
    if len(decoded) < reference["threshold"]:
        msg = f"Need at least {reference['threshold']} shares; got {len(decoded)}"
        raise AppError(msg)

    selected = decoded[: reference["threshold"]]
    result = bytearray(reference["secret_length"])

    for pos in range(len(result)):
        value = 0
        for i, (header_i, payload_i) in enumerate(selected):
            xi = header_i["index"]
            yi = payload_i[pos]
            basis = 1
            for j, (header_j, _) in enumerate(selected):
                if i == j:
                    continue
                xj = header_j["index"]
                basis = gf_mul(basis, gf_div(xj, xi ^ xj))
            value ^= gf_mul(yi, basis)
        result[pos] = value

    if hashlib.sha256(result).hexdigest() != reference["secret_sha256"]:
        msg = "Recovered data digest mismatch; shares may be inconsistent"
        raise AppError(msg)

    output = Path(args.output)
    atomic_write(output, bytes(result), force=args.force, mode=stat.S_IRUSR | stat.S_IWUSR)
    print(f"Recovered {len(result)} bytes to {output}")


# ---- age encryption rotation -----------------------------------------------


def age_run(age_bin: str, arguments: list[str]) -> None:

    import subprocess

    try:
        result = subprocess.run(
            [age_bin, *arguments], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False
        )
    except FileNotFoundError as exc:
        msg = f"Cannot find age executable: {age_bin}"
        raise AppError(msg) from exc
    if result.returncode:
        message = result.stderr.decode("utf-8", errors="replace").strip()
        raise AppError(f"age command failed (exit {result.returncode})" + (f": {message}" if message else ""))


def age_decrypt(age_bin: str, identities: list[str], ciphertext: Path, output: Path) -> None:
    args = ["--decrypt"]
    for identity in identities:
        args.extend(["--identity", identity])
    args.extend(["--output", str(output), str(ciphertext)])
    age_run(age_bin, args)


def age_encrypt(age_bin: str, recipients: list[str], plaintext: Path, output: Path) -> None:
    args: list[str] = []
    for recipient in recipients:
        args.extend(["--recipient", recipient])
    args.extend(["--output", str(output), str(plaintext)])
    age_run(age_bin, args)


def is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def command_age_rotate(args: argparse.Namespace) -> None:
    for raw in args.paths:
        path = Path(raw).resolve()
        if path.is_dir():
            _age_rotate_root(path, args)
        elif path.is_file():
            if path.suffix != ".age":
                print(f"warning: skipping non-.age file: {path}", file=sys.stderr)
                continue
            _age_rotate_root(path.parent, args, explicit_files=[path])
        else:
            print(f"warning: path not found: {raw}", file=sys.stderr)


def _age_rotate_root(root: Path, args: argparse.Namespace, explicit_files: list[Path] | None = None) -> None:

    import secrets
    import tempfile

    age_path = shutil.which(args.age_bin)
    if age_path is None:
        msg = f"Cannot find age executable: {args.age_bin}"
        raise AppError(msg)

    timestamp = time.strftime("%Y%m%d-%H%M%S")
    backup = root / f".age-rotate-backup-{timestamp}-{secrets.token_hex(3)}"
    backup.mkdir(mode=0o700)

    candidates: list[Path] = list(explicit_files) if explicit_files else []
    if not explicit_files:
        for current, dirs, files in os.walk(root, followlinks=False):
            current_path = Path(current)
            dirs[:] = [
                name
                for name in dirs
                if not (current_path / name).is_symlink() and (current_path / name).resolve() != backup.resolve()
            ]
            for name in files:
                path = current_path / name
                if path.suffix == ".age" and not path.is_symlink():
                    candidates.append(path)

    if not candidates:
        backup.rmdir()
        print("No .age files found.")
        return

    entries: list[dict[str, str]] = []
    try:
        with tempfile.TemporaryDirectory(prefix=".age-rotate-stage-", dir=root) as stage_name:
            stage = Path(stage_name)
            staged: list[tuple[Path, Path, Path]] = []

            # Prepare and verify every replacement before changing any original.
            for number, original in enumerate(sorted(candidates), start=1):
                relative = original.relative_to(root)
                plain = stage / f"{number}.plain"
                rotated = stage / f"{number}.rotated.age"
                verified = stage / f"{number}.verified"

                age_decrypt(age_path, args.identity, original, plain)
                age_encrypt(age_path, args.recipient, plain, rotated)
                age_decrypt(age_path, args.new_identity or args.identity, rotated, verified)

                if sha256_file(plain) != sha256_file(verified):
                    msg = f"Plaintext verification failed for {relative}"
                    raise AppError(msg)

                staged.append((original, rotated, relative))

            backup_files = backup / "files"
            for original, _, relative in staged:
                destination = backup_files / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(original, destination)
                entries.append({
                    "path": relative.as_posix(),
                    "backup_path": destination.relative_to(root).as_posix(),
                    "original_sha256": sha256_file(original),
                })

            manifest = {
                "format": "file-encryptor-age-rotate-rollback",
                "version": 1,
                "root": str(root),
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "entries": entries,
            }
            manifest_path = backup / "manifest.json"
            atomic_write(
                manifest_path,
                json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8") + b"\n",
                mode=stat.S_IRUSR | stat.S_IWUSR,
            )

            # Record replacement hashes in the manifest before applying changes.
            for entry, (_, rotated, _) in zip(entries, staged):
                entry["rotated_sha256"] = sha256_file(rotated)
            atomic_write(
                manifest_path,
                json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8") + b"\n",
                force=True,
                mode=stat.S_IRUSR | stat.S_IWUSR,
            )

            replaced: list[tuple[Path, Path]] = []
            try:
                for original, rotated, relative in staged:
                    replacement = original.with_name(f".{original.name}.rotate-tmp")
                    shutil.copy2(rotated, replacement)
                    os.replace(replacement, original)
                    replaced.append((original, backup_files / relative))
            except Exception:
                for original, saved in reversed(replaced):
                    restore_tmp = original.with_name(f".{original.name}.restore-tmp")
                    shutil.copy2(saved, restore_tmp)
                    os.replace(restore_tmp, original)
                raise

    except Exception:
        # Keep the backup directory if it contains useful recovery material.
        if not any(backup.iterdir()):
            backup.rmdir()
        raise

    print(f"Rotated {len(entries)} file(s).")
    print(f"Rollback manifest: {backup / 'manifest.json'}")
    print("Keep the backup directory until the new recipients have confirmed access.")


def command_age_rollback(args: argparse.Namespace) -> None:

    manifest_path = Path(args.manifest).resolve()
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        msg = f"Cannot read rollback manifest: {exc}"
        raise AppError(msg) from exc

    if (
        not isinstance(manifest, dict)
        or manifest.get("format") != "file-encryptor-age-rotate-rollback"
        or manifest.get("version") != 1
        or not isinstance(manifest.get("entries"), list)
    ):
        msg = "Unsupported or invalid rollback manifest"
        raise AppError(msg)

    root = Path(manifest.get("root", "")).resolve()
    if not root.is_dir():
        msg = f"Original directory is unavailable: {root}"
        raise AppError(msg)

    parsed: list[tuple[Path, Path, dict[str, Any]]] = []
    for entry in manifest["entries"]:
        if not isinstance(entry, dict):
            msg = "Invalid entry in rollback manifest"
            raise AppError(msg)
        original = (root / entry.get("path", "")).resolve()
        saved = (root / entry.get("backup_path", "")).resolve()
        if not is_within(original, root) or not is_within(saved, root):
            msg = "Manifest path escapes the original directory"
            raise AppError(msg)
        if not saved.is_file():
            msg = f"Missing rollback ciphertext: {saved}"
            raise AppError(msg)
        if not original.exists():
            msg = f"Current ciphertext is missing: {original}"
            raise AppError(msg)
        if not args.force and entry.get("rotated_sha256") and sha256_file(original) != entry["rotated_sha256"]:
            msg = f"Current file changed since rotation; refusing rollback: {original} (use --force to override)"
            raise AppError(msg)
        parsed.append((original, saved, entry))

    restored: list[tuple[Path, Path]] = []
    try:
        for original, saved, entry in parsed:
            if sha256_file(saved) != entry.get("original_sha256"):
                msg = f"Backup checksum mismatch: {saved}"
                raise AppError(msg)
            temp = original.with_name(f".{original.name}.rollback-tmp")
            shutil.copy2(saved, temp)
            os.replace(temp, original)
            restored.append((original, saved))
    except Exception:
        # Best-effort restore of the post-rotation state if rollback itself fails.
        # The rollback manifest does not contain rotated bytes; no automatic redo
        # is possible here, so already-restored files remain restored.
        raise

    print(f"Restored {len(restored)} file(s) from {manifest_path}")


# ---- Heuristic encrypted-file audit ----------------------------------------

# gzip
# ZIP
# JPEG
MAGIC_PREFIXES: tuple[bytes, ...] = (
    b"age-encryption.org/v1\n",
    b"-----BEGIN PGP MESSAGE-----",
    b"-----BEGIN AGE ENCRYPTED FILE-----",
    b"Salted__",
    b"\x1f\x8b",
    b"PK\x03\x04",
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"SQLite format 3\x00",
    b"%PDF-",
    b"\x7fELF",
    b"FESHARE\x00",
)


def shannon_entropy(data: bytes) -> float:

    if not data:
        return 0.0
    counts = [0] * 256
    for byte in data:
        counts[byte] += 1
    size = len(data)
    return -sum((count / size) * math.log2(count / size) for count in counts if count)


def command_encfs_audit(args: argparse.Namespace) -> None:

    index: dict[str, Any] = {}
    if args.key_backup_index:
        index_path = Path(args.key_backup_index)
        try:
            index = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            msg = f"Cannot read key-backup index: {exc}"
            raise AppError(msg) from exc
        if not isinstance(index, dict) or not isinstance(index.get("files", {}), dict):
            msg = 'Key-backup index must contain a "files" object'
            raise AppError(msg)

    backup_refs = index.get("files", {})
    for raw in args.paths:
        path = Path(raw).resolve()
        if path.is_dir():
            _encfs_audit_root(path, args, backup_refs)
        elif path.is_file():
            _encfs_audit_root(path.parent, args, backup_refs, explicit_files=[path])
        else:
            print(f"warning: path not found: {raw}", file=sys.stderr)


def _encfs_audit_root(
    root: Path, args: argparse.Namespace, backup_refs: dict[str, Any], explicit_files: list[Path] | None = None
) -> None:
    results: list[dict[str, Any]] = []

    candidates: list[Path] = list(explicit_files) if explicit_files else []
    if not explicit_files:
        for current, dirs, files in os.walk(root, followlinks=False):
            current_path = Path(current)
            dirs[:] = [
                name
                for name in dirs
                if not (current_path / name).is_symlink()
                and not name.startswith(".age-rotate-backup-")
                and not name.startswith(".age-rotate-stage-")
            ]
            candidates.extend(current_path / name for name in files)

    for path in candidates:
        if path.is_symlink() or not path.is_file():
            continue
        try:
            with path.open("rb") as stream:
                sample = stream.read(args.sample_bytes)
        except OSError as exc:
            print(f"WARNING: cannot read {path}: {exc}", file=sys.stderr)
            continue

        if len(sample) < args.min_bytes:
            continue
        if any(sample.startswith(prefix) for prefix in MAGIC_PREFIXES):
            continue

        entropy = shannon_entropy(sample)
        if entropy < args.min_entropy:
            continue

        relative = path.relative_to(root).as_posix()
        reference = backup_refs.get(relative)
        has_reference = isinstance(reference, str) and bool(reference.strip())
        results.append({
            "path": relative,
            "sample_bytes": len(sample),
            "entropy_bits_per_byte": round(entropy, 4),
            "status": "UNVERIFIED_KEY_BACKUP" if has_reference else "AT_RISK",
            "key_backup_reference": reference if has_reference else None,
        })

    results.sort(key=lambda item: item["path"])
    report = {
        "directory": str(root),
        "heuristic": {
            "minimum_sample_bytes": args.min_bytes,
            "sample_bytes": args.sample_bytes,
            "minimum_entropy_bits_per_byte": args.min_entropy,
            "note": "High entropy is not proof of encryption; key references are not verified.",
        },
        "candidates": results,
    }

    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(f"Scanned: {root}")
        print(f"High-entropy candidates: {len(results)} (threshold {args.min_entropy:.2f} bits/byte)")
        for item in results:
            print(f"{item['status']:22} entropy={item['entropy_bits_per_byte']:.4f}  {item['path']}")
            if item["key_backup_reference"]:
                print(f"  index reference: {item['key_backup_reference']}")
        print("Note: results are heuristic; verify candidates and backup references manually.")


# ---- CLI -------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="file-encryptor", description="Password-independent file security utilities.")
    commands = parser.add_subparsers(dest="command", required=True)

    secret = commands.add_parser("secret-share", help="split or recover a secret file")
    secret_sub = secret.add_subparsers(dest="secret_action", required=True)

    split = secret_sub.add_parser("split", help="split a file into Shamir shares")
    split.add_argument("input", help="file to split (use a random recovery key)")
    split.add_argument("--threshold", "-t", type=int, required=True, help="shares required")
    split.add_argument("--shares", "-n", type=int, required=True, help="total shares to create")
    split.add_argument("-O", "--out-dir", default=".", help="directory for share files")
    split.add_argument("-f", "--force", action="store_true", help="allow replacing existing output files")
    split.set_defaults(func=command_secret_split)

    recover = secret_sub.add_parser("recover", help="recover a file from shares")
    recover.add_argument("shares", nargs="+", help="share files")
    recover.add_argument("--output", "-o", required=True, help="recovered output path")
    recover.add_argument("-F", "--force", action="store_true", help="allow replacing the output file")
    recover.set_defaults(func=command_secret_recover)

    rotate = commands.add_parser("age-rotate", help="re-encrypt .age files for new recipients")
    rotate.add_argument(
        "paths",
        nargs="*",
        default=["."],
        metavar="PATH",
        help=".age files and/or directories to scan (default: current directory, recursive)",
    )
    rotate.add_argument(
        "-i", "--identity", action="append", required=True, help="old age identity file; repeat for multiple identities"
    )
    rotate.add_argument(
        "-N", "--new-identity", action="append", help="identity used to verify new ciphertext; defaults to --identity"
    )
    rotate.add_argument(
        "-r", "--recipient", action="append", required=True, help="new age recipient; repeat for multiple recipients"
    )
    rotate.add_argument("-a", "--age-bin", default="age", help="age executable (default: age)")
    rotate.set_defaults(func=command_age_rotate)

    rollback = commands.add_parser("age-rollback", help="restore original ciphertexts using a rotation manifest")
    rollback.add_argument("manifest", help="path to age-rotate manifest.json")
    rollback.add_argument("-R", "--force", action="store_true", help="restore even if current files changed")
    rollback.set_defaults(func=command_age_rollback)

    audit = commands.add_parser(
        "encfs-audit", help="heuristically find high-entropy files lacking key backup references"
    )
    audit.add_argument(
        "paths",
        nargs="*",
        default=["."],
        metavar="PATH",
        help="files and/or directories to scan (default: current directory, recursive)",
    )
    audit.add_argument(
        "-k", "--key-backup-index", help='JSON index, e.g. {"files":{"relative/file.age":"vault://ref"}}'
    )
    audit.add_argument("-m", "--min-entropy", type=float, default=7.5, help="entropy threshold (default: 7.5)")
    audit.add_argument("-M", "--min-bytes", type=int, default=256, help="minimum sample size (default: 256)")
    audit.add_argument(
        "-s", "--sample-bytes", type=int, default=65536, help="maximum leading bytes sampled per file (default: 65536)"
    )
    audit.add_argument("-j", "--json", action="store_true", help="emit JSON report")
    audit.set_defaults(func=command_encfs_audit)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if args.command == "secret-share" and args.secret_action == "split":
        if not (2 <= args.threshold <= args.shares <= 255):
            parser.error("require 2 <= --threshold <= --shares <= 255")
    if args.command == "encfs-audit":
        if args.min_bytes < 1 or args.sample_bytes < args.min_bytes:
            parser.error("require --sample-bytes >= --min-bytes >= 1")
        if not (0.0 <= args.min_entropy <= 8.0):
            parser.error("--min-entropy must be between 0 and 8")

    try:
        args.func(args)
    except AppError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
