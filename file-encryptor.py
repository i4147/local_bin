#!/data/data/com.termux/files/usr/bin/env python

"""PROMPT: file-encryptor.py - Shamir shares, age rotation, entropy audit.

PURPOSE & SCOPE
- Implement a single-file Python 3.11+ CLI named file-encryptor (shebang
  '#!/data/data/com.termux/files/usr/bin/env python', 'from __future__ import annotations')
  bundling four password-independent file-security utilities: Shamir secret sharing
  (split/recover,GF(256)), age ciphertext rotation with rollback manifest, rollback, and a
  heuristic high-entropy file audit.
- Stdlib only: argparse, contextlib, hashlib, json, math, os, pathlib.Path, shutil, stat,
  struct, sys, time, typing.Any; lazily imported: tempfile, secrets, subprocess.
- Expected user-facing failures raise AppError(Exception) ('Expected, user-facing application
  error.'); main catches AppError and OSError, prints 'error: {exc}' to stderr and returns 2.

CLI SURFACE (build_parser(); prog='file-encryptor', description 'Password-independent file
security utilities.'; the description is a literal string, not the docstring)
- Subparsers dest='command', required=True.
- 'secret-share' (help 'split or recover a secret file') has nested subparsers
  dest='secret_action', required=True:
  - 'split': positional input (file to split; use a random recovery key); --threshold/-t
    type=int required (shares required); --shares/-n type=int required (total shares to
    create); -O/--out-dir default '.'; -f/--force store_true (allow replacing existing output
    files).
  - 'recover': positional shares nargs='+' (share files); --output/-o required; -F/--force
    store_true (allow replacing the output file).
- 'age-rotate' (re-encrypt .age files for new recipients): paths nargs='*' default ['.']
  metavar PATH; -i/--identity action='append' required (old age identity file; repeatable);
  -N/--new-identity action='append' (identity used to verify new ciphertext; defaults to
  --identity); -r/--recipient action='append' required (new age recipient; repeatable);
  -a/--age-bin default 'age'.
- 'age-rollback': positional manifest (path to age-rotate manifest.json); -R/--force
  store_true (restore even if current files changed).
- 'encfs-audit' (heuristically find high-entropy files lacking key backup references): paths
  nargs='*' default ['.'] metavar PATH; -k/--key-backup-index (JSON index, e.g.
  '{"files":{"relative/file.age":"vault://ref"}}'); -m/--min-entropy type=float default 7.5;
  -M/--min-bytes type=int default 256; -s/--sample-bytes type=int default 65536; -j/--json
  store_true.
- main() -> int (no argv parameter): after parse_args, cross-validate: split requires
  2 <= threshold <= shares <= 255 (parser.error 'require 2 <= --threshold <= --shares <= 255');
  encfs-audit requires --sample-bytes >= --min-bytes >= 1 (parser.error 'require
  --sample-bytes >= --min-bytes >= 1') and 0.0 <= --min-entropy <= 8.0 (parser.error
  '--min-entropy must be between 0 and 8'). Then run args.func(args); AppError/OSError ->
  'error: {exc}' on stderr, exit 2; success exit 0. __main__ guard: raise SystemExit(main()).

CONSTANTS & HELPERS
- SHARE_MAGIC: bytes = b'FESHARE' plus one NUL byte; SHARE_VERSION: int = 1;
  MAX_HEADER_SIZE: int = 16*1024; CHECKSUM_SIZE: int = 32.
- sha256_file(path) -> str: stream the file in 1 MiB chunks into hashlib.sha256, return
  hexdigest.
- atomic_write(path: Path, data: bytes, *, force: bool = False, mode: int | None = None) ->
  None: mkdir parents; if path exists and not force raise AppError('Refusing to overwrite
  existing file: {path}'); tempfile.mkstemp(prefix='.{path.name}.', dir=parent); if mode is
  given os.fchmod; write/flush/fsync via os.fdopen; re-check the exists/force condition;
  os.replace; on any exception close the fd (suppressed), unlink the temp (missing_ok) and
  re-raise.

GF(256) ARITHMETIC (field polynomial x^8 + x^4 + x^3 + x + 1, reduction constant 0x11B)
- gf_mul(a, b) -> int: shift-and-XOR multiply reducing the high bit with 0x11B.
- gf_pow(value, exponent) -> int: square-and-multiply over gf_mul.
- gf_div(a, b) -> int: b == 0 raises AppError('Invalid share set: division by zero in
  GF(256)'); otherwise gf_mul(a, gf_pow(b, 254)).

SHAMIR SECRET SHARING
- make_share_payload(secret: bytes, threshold: int, index: int) -> bytes: draw
  secrets.token_bytes(len(secret) * (threshold - 1)) random coefficients; for each secret
  byte evaluate an independent degree-(threshold-1) polynomial at x = index: value starts as
  the secret byte and XOR-accumulates gf_mul(coefficient_k, index**k) for k = 1..threshold-1
  (powers of index computed by repeated gf_mul); output one byte per secret byte.
- Share file layout (version 1): 8-byte magic; 4-byte unsigned big-endian header length; N
  bytes UTF-8 JSON header (json.dumps with sort_keys=True, separators=(',', ':'),
  ensure_ascii=True); S bytes payload (one polynomial evaluation per secret byte); 32-byte
  SHA-256 digest of (header bytes || payload). The checksum detects accidental damage only,
  not tampering; the embedded secret digest enables wrong-reconstruction detection but
  enables guessing attacks on low-entropy secrets - the tool targets randomly generated
  recovery keys, not passwords.
- encode_share(header: dict[str, Any], payload: bytes) -> bytes assembles the layout;
  header over 16 KiB raises AppError('Share header is unexpectedly large').
- decode_share(path: Path) -> tuple[dict[str, Any], bytes] validates in order: read errors ->
  'Cannot read share {path}: {exc}'; too-short or wrong magic -> 'Not a file-encryptor
  share: {path}'; header length outside 1..MAX_HEADER_SIZE -> 'Invalid share header length';
  truncated -> 'Truncated share file: {path}'; checksum mismatch (secrets.compare_digest of
  SHA-256(header||payload)) -> 'Share checksum mismatch (corrupt or modified file): {path}';
  bad JSON/UTF-8 -> 'Invalid share header: {path}'; header keys must be exactly {format,
  version, threshold, total, index, secret_length, secret_sha256} -> 'Unexpected share header
  fields: {path}'; format must equal 'file-encryptor-secret-share' -> 'Unsupported share
  format: {path}'; version must equal 1 -> 'Unsupported share version: {version}';
  threshold/total/index/secret_length must be int (type check) -> 'Invalid numeric share
  metadata: {path}'; 2 <= threshold <= total <= 255 -> 'Invalid threshold or share count';
  1 <= index <= total -> 'Invalid share index: {path}'; secret_length == len(payload) ->
  'Share payload length mismatch: {path}'; secret_sha256 must be a 64-char str -> 'Invalid
  secret digest in share header: {path}'.
- command_secret_split: input must be an existing regular file else AppError('Input is not a
  regular file: {source}'); create out_dir; share filenames '{input.name}.share-{index:02d}
  -of-{shares:02d}.feshare' for index 1..shares; without --force refuse if any exists
  (AppError 'Refusing to overwrite: ' + comma-joined existing paths); write each share with
  atomic_write(..., force=args.force, mode=stat.S_IRUSR | stat.S_IWUSR); on failure delete
  already-created files (only when not --force) to avoid partial sets, then re-raise. Print
  'Created {shares} shares; any {threshold} can recover the input.' followed by each path.
- command_secret_recover: fewer than 2 share paths -> AppError('Provide at least two share
  files'); decode all; headers must agree on format, version, threshold, total,
  secret_length and secret_sha256 else 'Shares do not belong to the same set'; duplicate
  indices -> 'Duplicate share index supplied'; fewer than threshold -> 'Need at least
  {threshold} shares; got {n}'; use the first threshold shares; per byte reconstruct via
  Lagrange interpolation at x = 0: value = XOR over i of gf_mul(y_i, product over j != i of
  gf_div(x_j, x_i XOR x_j)); verify SHA-256 of the result equals secret_sha256 else
  'Recovered data digest mismatch; shares may be inconsistent'; atomic_write(output, ...,
  force=args.force, mode 0o600); print 'Recovered {n} bytes to {output}'.

AGE ROTATION (delegates to the external age CLI)
- age_run(age_bin, arguments) -> None: subprocess.run([age_bin, *arguments], stdin=DEVNULL,
  stdout=PIPE, stderr=PIPE, check=False); FileNotFoundError -> AppError('Cannot find age
  executable: {age_bin}'); nonzero exit -> AppError('age command failed (exit {code})' plus
  ': {stderr}' when stderr (utf-8/replace, stripped) is non-empty).
- age_decrypt(age_bin, identities, ciphertext, output): ['--decrypt', ('--identity', i)...,
  '--output', str(output), str(ciphertext)].
- age_encrypt(age_bin, recipients, plaintext, output): [('--recipient', r)..., '--output',
  str(output), str(plaintext)].
- is_within(path, root) -> bool: True when path.resolve() is under root.resolve().
- command_age_rotate: each path arg resolved; directories rotate recursively; files must end
  '.age' else 'warning: skipping non-.age file: {path}' to stderr and then rotate that single
  file under its parent; missing paths warn 'warning: path not found: {raw}' on stderr.
- _age_rotate_root(root, args, explicit_files: list[Path] | None = None): locate the binary
  with shutil.which(args.age_bin) else AppError('Cannot find age executable: {args.age_bin}');
  create '{root}/.age-rotate-backup-{%Y%m%d-%H%M%S}-{secrets.token_hex(3)}' with mode 0o700;
  candidates = explicit files, else os.walk(root, followlinks=False) pruning symlinked
  directories and the backup dir itself, collecting non-symlink .age files. No candidates ->
  rmdir the backup and print 'No .age files found.'. Otherwise, inside a
  tempfile.TemporaryDirectory('.age-rotate-stage-', dir=root): for each candidate (sorted,
  numbered from 1) stage plain/rotated/verified files; decrypt with --identity, re-encrypt
  with --recipient, decrypt again with --new-identity or --identity; AppError('Plaintext
  verification failed for {relative}') when sha256_file(plain) != sha256_file(verified).
  Then copy originals into backup/files/<relative> (copy2, parents created) building entries
  {'path', 'backup_path', 'original_sha256'} (posix relative paths); write manifest.json
  {'format': 'file-encryptor-age-rotate-rollback', 'version': 1, 'root': str(root),
  'created_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'entries': [...]} as
  json indent=2 sort_keys + trailing newline, mode 0o600; then record 'rotated_sha256' per
  entry and rewrite the manifest with force=True. Finally replace each original via copy2 to
  a '.{name}.rotate-tmp' sibling plus os.replace; if any replacement fails, restore the
  already-replaced files from the backup via '.{name}.restore-tmp' siblings and re-raise. On
  any outer failure remove the backup directory only when empty, then re-raise. Success
  prints 'Rotated {n} file(s).', 'Rollback manifest: {path}' and 'Keep the backup directory
  until the new recipients have confirmed access.'.
- command_age_rollback: read and parse manifest (OSError/decode/JSON errors ->
  AppError('Cannot read rollback manifest: {exc}')); must be a dict with format
  'file-encryptor-age-rotate-rollback', version 1 and a list 'entries' else
  'Unsupported or invalid rollback manifest'; root = manifest['root'] resolved, must be a
  directory else 'Original directory is unavailable: {root}'; each entry must be a dict;
  original = (root/entry['path']).resolve(), saved = (root/entry['backup_path']).resolve();
  both must stay inside root else 'Manifest path escapes the original directory'; saved must
  exist else 'Missing rollback ciphertext: {saved}'; original must exist else 'Current
  ciphertext is missing: {original}'; without --force, when entry has 'rotated_sha256' and
  the current file hash differs -> 'Current file changed since rotation; refusing rollback:
  {original} (use --force to override)'. Restore loop: backup checksum must equal
  'original_sha256' else 'Backup checksum mismatch: {saved}'; copy2 to '.{name}.rollback-tmp'
  and os.replace. Print 'Restored {n} file(s) from {manifest}'.

ENTROPY AUDIT
- MAGIC_PREFIXES: tuple of known-plaintext prefixes to skip: b'age-encryption.org/v1' +
  newline; b'-----BEGIN PGP MESSAGE-----'; b'-----BEGIN AGE ENCRYPTED FILE-----';
  b'Salted__'; gzip (chr(31) + chr(139)); ZIP ('PK' + chr(3) + chr(4)); PNG (chr(137) +
  'PNG' + CR + LF + chr(26) + newline); JPEG (chr(255) + chr(216) + chr(255)); b'SQLite
  format 3' + NUL; b'%PDF-'; chr(127) + b'ELF'; the FESHARE magic.
- shannon_entropy(data: bytes) -> float: byte-frequency Shannon entropy in bits/byte; 0.0
  for empty input.
- command_encfs_audit: optional -k index loaded as JSON; must be a dict whose 'files' value
  is a dict else AppError('Key-backup index must contain a "files" object'); path args are
  resolved: directories audited recursively, single files audited under their parent,
  missing paths warn on stderr.
- _encfs_audit_root(root, args, backup_refs, explicit_files=None): os.walk(followlinks=
  False) pruning symlinked directories and names starting '.age-rotate-backup-' or
  '.age-rotate-stage-'; consider regular non-symlink files; read at most --sample-bytes
  (read errors print 'WARNING: cannot read {path}: {exc}' to stderr and skip); skip samples
  shorter than --min-bytes, files starting with a MAGIC_PREFIX, and entropy below
  --min-entropy. A candidate record is {'path': posix-relative, 'sample_bytes': len,
  'entropy_bits_per_byte': round(entropy, 4), 'status': 'UNVERIFIED_KEY_BACKUP' when the
  key-backup index has a non-empty string reference for the path else 'AT_RISK',
  'key_backup_reference': the reference or None}. Sort by path. Report object: {'directory':
  str(root), 'heuristic': {'minimum_sample_bytes', 'sample_bytes',
  'minimum_entropy_bits_per_byte', 'note': 'High entropy is not proof of encryption; key
  references are not verified.'}, 'candidates': [...]}. --json prints json.dumps(report,
  indent=2, sort_keys=True); otherwise print 'Scanned: {root}', 'High-entropy candidates:
  {n} (threshold {min_entropy:.2f} bits/byte)', per item '{status:22} entropy={entropy:.4f}
  {path}' (status left-aligned in 22 columns) plus '  index reference: {ref}' when present,
  and a closing 'Note: results are heuristic; verify candidates and backup references
  manually.'.

EDGE CASES & ERROR HANDLING
- The split cleanup deletes files only this invocation created and only without --force.
- Rollback refuses drift without --force and verifies backup checksums; no automatic redo
  exists if rollback itself fails midway.
- Symlinked directories are never followed during rotation or audit walks; share files and
  manifests are written 0o600.
- All AppError/OSError messages go to stderr with exit code 2; argparse errors exit 2 via
  parser.error.

NON-FUNCTIONAL
- Atomic replacement everywhere (mkstemp + fsync + os.replace); rotation stages and verifies
  every replacement before touching any original; manifest records both original and rotated
  hashes before files are replaced.
- Streaming hash for large files; audit samples only the leading bytes (default 64 KiB).
- Share recovery is O(secret_len * threshold^2) GF operations; splitting is O(secret_len *
  threshold) with fresh randomness per share from the secrets module."""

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
