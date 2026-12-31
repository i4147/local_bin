#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: password-manager.py, an encrypted local password vault CLI.

PURPOSE & SCOPE
- Implement "password-manager-cli": an experimental, NOT AUDITED prototype that stores
  name-to-secret entries in a single encrypted vault file. There is no recovery if the master
  password is forgotten, and Python cannot reliably erase secrets from memory; the argparse
  description must be the exact string "Experimental encrypted local store " + chr(8212)
  + " NOT AUDITED." (em dash).
- Platforms: POSIX (Linux/Termux primary) and Windows. Shebang (first line above the docstring):
  the Termux env path /data/data/com.termux/files/usr/bin/env followed by "python".
- Hard deps, imported at module load inside try/except ImportError: argon2.low_level.Type,
  argon2.low_level.hash_secret_raw, cryptography.exceptions.InvalidTag, and
  cryptography.hazmat.primitives.ciphers.aead.AESGCM. On ImportError raise SystemExit with the
  exact message "Missing dependencies. Install them with: python -m pip install cryptography
  argon2-cffi" chained from the original error.
- Platform-specific stdlib modules fcntl (POSIX) and msvcrt (Windows) must be imported in a
  guarded way (each in its own try/except ImportError) so the module imports on both platforms.
- Optional dep pyperclip is imported lazily, only inside the clipboard function.

VAULT FILE FORMAT
- Constants, exact: MAGIC = b"PMVAULT\x00"; VERSION = 1; KDF_ARGON2ID = 1; ARGON_TIME_COST = 3;
  ARGON_MEMORY_KIB = 64 * 1024; ARGON_PARALLELISM = 2; SALT_SIZE = 16; NONCE_SIZE = 12;
  KEY_SIZE = 32; MAX_VAULT_SIZE = 16 * 1024 * 1024; MAX_NAME_LENGTH = 256;
  CLIPBOARD_CLEAR_SECONDS = 20.
- HEADER = struct.Struct(">8sBBIII16s12s"): magic, version (B), kdf id (B), time_cost (I),
  memory_kib (I), parallelism (I), salt (16s), nonce (12s); 50 bytes, big-endian fields.
- File layout: header bytes followed by AES-GCM ciphertext+tag. Plaintext is UTF-8 JSON of
  {"entries": {name: secret}} built with json.dumps(..., ensure_ascii=False, sort_keys=True,
  separators=(",", ":")). The header is passed as AES-GCM associated data (authenticated, not
  encrypted). Every encode draws a fresh salt and nonce via secrets.token_bytes and re-derives
  the key with the fixed ARGON_* parameters.

PUBLIC INTERFACE (exact top-level names and signatures)
- class VaultError(Exception): every anticipated user-facing failure; main() maps it to exit 1.
- def default_vault_path() -> Path: returns Path.home() / ".password-manager-cli" / "vault.bin".
- def validate_name(name: str) -> None: reject empty names, length over MAX_NAME_LENGTH, or an
  embedded NUL; VaultError message is the f-string "Entry names must be 1" then en dash
  chr(8211) then "{MAX_NAME_LENGTH} characters."
- def read_master_password(args: argparse.Namespace, *, confirm: bool = False) -> str:
  with args.master_password_stdin set, read one stdin line, rstrip "\r\n"; empty -> VaultError
  "No master password was read from stdin."; when confirm is also true, print to stderr "Warning:
  stdin mode skips confirmation of the new master password." Otherwise getpass("Master password:
  ") (empty -> "The master password cannot be empty."); when confirm, also getpass("Confirm
  master password: ") and on mismatch VaultError "The master passwords did not match."
- def derive_key(password: str, salt: bytes, time_cost: int, memory_kib: int,
  parallelism: int) -> bytes: first validate KDF bounds (values come from the file header):
  1 <= time_cost <= 10, 8 * 1024 <= memory_kib <= 256 * 1024, 1 <= parallelism <= 8 and
  memory_kib >= 8 * parallelism; each violation raises VaultError "Unsupported Argon2id
  time-cost parameter." / "Unsupported Argon2id memory parameter." / "Unsupported Argon2id
  parallelism parameter." Then copy the UTF-8 password into a bytearray and call
  argon2 hash_secret_raw(secret=..., salt=salt, time_cost=time_cost, memory_cost=memory_kib,
  parallelism=parallelism, hash_len=KEY_SIZE, type=Type.ID); wrap any other exception as
  VaultError "Could not derive the encryption key."; zero the password bytearray in finally.
- def validate_vault_path(path: Path) -> None: reject symlinks ("Refusing to use a vault path
  that is a symbolic link."), non-files (f"No vault found at {path}. Run the 'init' command
  first."), size over MAX_VAULT_SIZE ("Vault file is larger than the supported size limit."),
  and on POSIX any group/other permission bits, mode & 0o077 ("Vault permissions are too open;
  restrict the file to its owner (for example: chmod 600 <vault-file>).").
- def decode_vault(data: bytes, password: str) -> dict[str, str]: require HEADER.size + 16 <=
  len(data) <= MAX_VAULT_SIZE ("Vault has an invalid size."); HEADER.unpack (struct.error ->
  "Vault header is malformed."); require magic, version and kdf match ("Vault format or version
  is not supported."); derive the key; AESGCM(key).decrypt(nonce, data[HEADER.size:], header);
  InvalidTag -> "Could not authenticate the vault. The password may be wrong, or the file may be
  damaged or modified."; other exceptions -> "Could not decrypt the vault."; JSON/UTF-8 errors ->
  "Authenticated vault contents are malformed."; require a dict payload whose key set is exactly
  {"entries"} ("Vault contents have an unsupported structure.") with entries a str->str dict
  ("Vault entries are malformed.") and every name passing validate_name.
- def encode_vault(entries: dict[str, str], password: str) -> bytes: build the header with fresh
  salt/nonce and the fixed ARGON_* params, derive the key, encrypt the canonical JSON; failures ->
  "Could not encrypt the vault contents."; result over MAX_VAULT_SIZE -> "Vault would exceed the
  supported size limit."
- def fsync_directory(directory: Path) -> None: best-effort fsync of a directory fd
  (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)), fully suppressing OSError; no-op off POSIX.
- def atomic_write(path: Path, data: bytes) -> None: mkdir parents (exist_ok, mode 0o700);
  tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent); on POSIX os.fchmod(fd, 0o600);
  write, flush, os.fsync, then os.replace onto path, then fsync_directory(path.parent); on any
  failure unlink the temp file (suppressing OSError) and re-raise.
- def save_vault(path: Path, entries: dict[str, str], password: str) -> None: encode; if path
  already exists, run validate_vault_path then atomic_write a backup of the previous raw bytes to
  path.with_name(path.name + ".bak"); then atomic_write the new vault.
- @contextmanager def vault_lock(path: Path) -> Iterator[None]: exclusive lock on
  path.with_name(path.name + ".lock"), opened with os.O_CREAT | os.O_RDWR and mode 0o600. POSIX:
  fchmod 0o600, fcntl.flock LOCK_EX before yield and LOCK_UN after. Windows: os.chmod 0o600,
  write one NUL byte if the file is empty, then msvcrt.locking(fd, msvcrt.LK_LOCK, 1) on byte 0
  and msvcrt.locking(fd, msvcrt.LK_UNLCK, 1) to release (lseek 0 before each). Any other OS ->
  VaultError "File locking is not supported on this platform." Always close the fd in finally.
- def load_vault(path: Path, password: str) -> dict[str, str]: validate_vault_path, then
  path.read_bytes() (OSError -> VaultError f"Could not read vault: {exc}"), then decode_vault.
- def read_entry_secret(args: argparse.Namespace) -> str: with args.secret_stdin, read one stdin
  line rstrip "\r\n" (empty -> "No entry secret was read from stdin."), else
  getpass("Entry secret: ").
- def copy_entry_to_clipboard(secret: str) -> None: import pyperclip (missing -> VaultError
  "Clipboard support requires pyperclip: python -m pip install pyperclip"); pyperclip.copy,
  remember sha256(secret UTF-8); print f"Copied. Clipboard will be checked and cleared after
  {CLIPBOARD_CLEAR_SECONDS}s."; sleep CLIPBOARD_CLEAR_SECONDS (KeyboardInterrupt ignored); then
  paste and hash again: if hmac.compare_digest matches, copy("") and print "Clipboard cleared.";
  else print "Clipboard changed; left it untouched."; any clipboard check failure prints "Could
  not check or clear the clipboard." to stderr.
- def build_parser() -> argparse.ArgumentParser; def main() -> int; guard block runs
  raise SystemExit(main()).

CLI SURFACE
- Global options: --vault PATH (type=Path, default default_vault_path(), help
  f"vault file (default: {default_vault_path()})"); --master-password-stdin (store_true, help
  "read the master password from one line of stdin, not argv").
- Subparsers, dest="command", required: init ("create a new empty vault"); set ("add or replace
  an entry") with positional name and --secret-stdin (store_true, help "read the entry secret
  from one line of stdin"); get ("print an entry secret to stdout"), copy ("copy an entry secret
  to the clipboard") and delete ("delete an entry"), each with positional name; list ("list
  entry names"); check ("authenticate and validate the vault").
- main(): path = args.vault.expanduser(). init: mkdir the parent (mode 0o700), then under
  vault_lock refuse if path exists (f"A vault already exists at {path}."), read the master
  password with confirm=True, save an empty vault, print f"Created vault at {path}", return 0.
  set: validate_name, then if both --master-password-stdin and --secret-stdin -> VaultError
  "Cannot read both passwords from the same stdin stream." get/copy/delete: validate_name.
  All non-init commands then run under vault_lock: read_master_password(args), load_vault, then
  dispatch: set stores read_entry_secret(args) and saves ("Entry saved."); get/copy/delete
  require the name to exist ("No entry with that name.") - get prints the secret to stdout,
  copy calls copy_entry_to_clipboard, delete removes the entry and saves ("Entry deleted.");
  list prints sorted names one per line; check prints f"Vault OK: authenticated; {len(entries)}
  entr(ies).".
- Exit codes: 0 on success; 1 for VaultError or OSError (stderr line "Error: {exc}"); 130 for
  KeyboardInterrupt (stderr line "\nInterrupted.").

NON-FUNCTIONAL
- Atomicity: vault writes always go through atomic_write (temp file + fsync + os.replace +
  directory fsync) and keep a .bak of the previous vault; never modify the vault in place.
- Concurrency: every vault read/write is serialized by the adjacent .lock file.
- Security posture: fresh salt and nonce per save; KDF parameter bounds validated before any
  expensive derivation (defends forged headers); header authenticated as AAD; vault permission
  and symlink checks; best-effort zeroization of the password buffer; constant-time clipboard
  comparison via hmac.compare_digest; secrets only via getpass or stdin, never argv."""

from __future__ import annotations
import argparse
from contextlib import contextmanager, suppress
import fcntl
import getpass
import hashlib
import hmac
import json
import msvcrt
import os
from pathlib import Path
import struct
import sys
import time
from typing import Iterator


try:
    from argon2.low_level import Type, hash_secret_raw
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError as exc:
    msg = "Missing dependencies. Install them with: python -m pip install cryptography argon2-cffi"
    raise SystemExit(msg) from exc


# The entire fixed-size header is authenticated as AES-GCM associated data.
MAGIC: bytes = b"PMVAULT\x00"
VERSION: int = 1
KDF_ARGON2ID: int = 1
HEADER = struct.Struct(">8sBBIII16s12s")

ARGON_TIME_COST: int = 3
ARGON_MEMORY_KIB: int = 64 * 1024
ARGON_PARALLELISM: int = 2
SALT_SIZE: int = 16
NONCE_SIZE: int = 12
KEY_SIZE: int = 32
MAX_VAULT_SIZE: int = 16 * 1024 * 1024
MAX_NAME_LENGTH: int = 256
CLIPBOARD_CLEAR_SECONDS: int = 20


class VaultError(Exception):
    """Expected, user-facing vault error."""


def default_vault_path() -> Path:
    return Path.home() / ".password-manager-cli" / "vault.bin"


def validate_name(name: str) -> None:
    if not name or len(name) > MAX_NAME_LENGTH or "\x00" in name:
        msg = f"Entry names must be 1–{MAX_NAME_LENGTH} characters."
        raise VaultError(msg)


def read_master_password(args: argparse.Namespace, *, confirm: bool = False) -> str:
    if args.master_password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
        if not password:
            msg = "No master password was read from stdin."
            raise VaultError(msg)
        if confirm:
            print("Warning: stdin mode skips confirmation of the new master password.", file=sys.stderr)
        return password

    password = getpass.getpass("Master password: ")
    if not password:
        msg = "The master password cannot be empty."
        raise VaultError(msg)

    if confirm:
        repeated = getpass.getpass("Confirm master password: ")
        if password != repeated:
            msg = "The master passwords did not match."
            raise VaultError(msg)

    return password


def derive_key(password: str, salt: bytes, time_cost: int, memory_kib: int, parallelism: int) -> bytes:
    # Bound parameters before doing expensive work on values from the file.
    if not (1 <= time_cost <= 10):
        msg = "Unsupported Argon2id time-cost parameter."
        raise VaultError(msg)
    if not (8 * 1024 <= memory_kib <= 256 * 1024):
        msg = "Unsupported Argon2id memory parameter."
        raise VaultError(msg)
    if not (1 <= parallelism <= 8) or memory_kib < 8 * parallelism:
        msg = "Unsupported Argon2id parallelism parameter."
        raise VaultError(msg)

    password_buffer = bytearray(password.encode("utf-8"))
    try:
        # The temporary bytes copy and Python/runtime copies cannot be reliably
        # erased; see the security warning in this file's docstring.
        return hash_secret_raw(
            secret=bytes(password_buffer),
            salt=salt,
            time_cost=time_cost,
            memory_cost=memory_kib,
            parallelism=parallelism,
            hash_len=KEY_SIZE,
            type=Type.ID,
        )
    except Exception as exc:
        msg = "Could not derive the encryption key."
        raise VaultError(msg) from exc
    finally:
        for index in range(len(password_buffer)):
            password_buffer[index] = 0


def validate_vault_path(path: Path) -> None:
    if path.is_symlink():
        msg = "Refusing to use a vault path that is a symbolic link."
        raise VaultError(msg)
    if not path.is_file():
        msg = f"No vault found at {path}. Run the 'init' command first."
        raise VaultError(msg)
    if path.stat().st_size > MAX_VAULT_SIZE:
        msg = "Vault file is larger than the supported size limit."
        raise VaultError(msg)
    if os.name == "posix" and path.stat().st_mode & 0o077:
        msg = "Vault permissions are too open; restrict the file to its owner (for example: chmod 600 <vault-file>)."
        raise VaultError(msg)


def decode_vault(data: bytes, password: str) -> dict[str, str]:
    if len(data) < HEADER.size + 16 or len(data) > MAX_VAULT_SIZE:
        msg = "Vault has an invalid size."
        raise VaultError(msg)

    header = data[: HEADER.size]
    try:
        magic, version, kdf, time_cost, memory_kib, parallelism, salt, nonce = HEADER.unpack(header)
    except struct.error as exc:
        msg = "Vault header is malformed."
        raise VaultError(msg) from exc

    if magic != MAGIC or version != VERSION or kdf != KDF_ARGON2ID:
        msg = "Vault format or version is not supported."
        raise VaultError(msg)

    key = derive_key(password, salt, time_cost, memory_kib, parallelism)
    try:
        plaintext = AESGCM(key).decrypt(nonce, data[HEADER.size :], header)
    except InvalidTag as exc:
        msg = "Could not authenticate the vault. The password may be wrong, or the file may be damaged or modified."
        raise VaultError(msg) from exc
    except Exception as exc:
        msg = "Could not decrypt the vault."
        raise VaultError(msg) from exc

    try:
        payload = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        msg = "Authenticated vault contents are malformed."
        raise VaultError(msg) from exc

    if not isinstance(payload, dict) or set(payload) != {"entries"}:
        msg = "Vault contents have an unsupported structure."
        raise VaultError(msg)

    entries = payload["entries"]
    if not isinstance(entries, dict):
        msg = "Vault entries are malformed."
        raise VaultError(msg)

    for name, value in entries.items():
        if not isinstance(name, str) or not isinstance(value, str):
            msg = "Vault entries are malformed."
            raise VaultError(msg)
        validate_name(name)

    return entries


def encode_vault(entries: dict[str, str], password: str) -> bytes:
    import secrets

    salt = secrets.token_bytes(SALT_SIZE)
    nonce = secrets.token_bytes(NONCE_SIZE)
    header = HEADER.pack(
        MAGIC, VERSION, KDF_ARGON2ID, ARGON_TIME_COST, ARGON_MEMORY_KIB, ARGON_PARALLELISM, salt, nonce
    )
    key = derive_key(password, salt, ARGON_TIME_COST, ARGON_MEMORY_KIB, ARGON_PARALLELISM)

    try:
        plaintext = json.dumps({"entries": entries}, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
        encrypted = AESGCM(key).encrypt(nonce, plaintext, header)
    except Exception as exc:
        msg = "Could not encrypt the vault contents."
        raise VaultError(msg) from exc

    result = header + encrypted
    if len(result) > MAX_VAULT_SIZE:
        msg = "Vault would exceed the supported size limit."
        raise VaultError(msg)
    return result


def fsync_directory(directory: Path) -> None:
    if os.name != "posix":
        return
    try:
        fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        # Some filesystems do not support syncing directories.
        pass


def atomic_write(path: Path, data: bytes) -> None:
    import tempfile

    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary_path = Path(temporary_name)

    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

        os.replace(temporary_path, path)
        fsync_directory(path.parent)
    except Exception:
        with suppress(OSError):
            temporary_path.unlink()
        raise


def save_vault(path: Path, entries: dict[str, str], password: str) -> None:
    encrypted = encode_vault(entries, password)

    if path.exists():
        validate_vault_path(path)
        # Keep the previous encrypted vault as a backup before replacing it.
        atomic_write(path.with_name(path.name + ".bak"), path.read_bytes())

    atomic_write(path, encrypted)


@contextmanager
def vault_lock(path: Path) -> Iterator[None]:
    """Lock a neighboring file while reading or changing the vault."""
    lock_path = path.with_name(path.name + ".lock")
    flags = os.O_CREAT | os.O_RDWR
    fd = os.open(lock_path, flags, 0o600)

    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        elif os.name == "nt":
            os.chmod(lock_path, 0o600)
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            msg = "File locking is not supported on this platform."
            raise VaultError(msg)
    finally:
        os.close(fd)


def load_vault(path: Path, password: str) -> dict[str, str]:
    validate_vault_path(path)
    try:
        data = path.read_bytes()
    except OSError as exc:
        msg = f"Could not read vault: {exc}"
        raise VaultError(msg) from exc
    return decode_vault(data, password)


def read_entry_secret(args: argparse.Namespace) -> str:
    if args.secret_stdin:
        secret = sys.stdin.readline().rstrip("\r\n")
        if not secret:
            msg = "No entry secret was read from stdin."
            raise VaultError(msg)
        return secret
    return getpass.getpass("Entry secret: ")


def copy_entry_to_clipboard(secret: str) -> None:
    import pyperclip

    try:
        pass
    except ImportError as exc:
        msg = "Clipboard support requires pyperclip: python -m pip install pyperclip"
        raise VaultError(msg) from exc

    try:
        pyperclip.copy(secret)
        expected_hash = hashlib.sha256(secret.encode("utf-8")).digest()
    except Exception as exc:
        msg = f"Could not access the clipboard: {exc}"
        raise VaultError(msg) from exc

    print(f"Copied. Clipboard will be checked and cleared after {CLIPBOARD_CLEAR_SECONDS}s.")
    try:
        time.sleep(CLIPBOARD_CLEAR_SECONDS)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            current = pyperclip.paste()
            current_hash = hashlib.sha256(current.encode("utf-8")).digest()
            if hmac.compare_digest(current_hash, expected_hash):
                pyperclip.copy("")
                print("Clipboard cleared.")
            else:
                print("Clipboard changed; left it untouched.")
        except Exception:
            print("Could not check or clear the clipboard.", file=sys.stderr)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Experimental encrypted local store — NOT AUDITED.")
    parser.add_argument(
        "--vault", type=Path, default=default_vault_path(), help=f"vault file (default: {default_vault_path()})"
    )
    parser.add_argument(
        "--master-password-stdin", action="store_true", help="read the master password from one line of stdin, not argv"
    )

    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="create a new empty vault")

    set_parser = commands.add_parser("set", help="add or replace an entry")
    set_parser.add_argument("name")
    set_parser.add_argument("--secret-stdin", action="store_true", help="read the entry secret from one line of stdin")

    for command, help_text in (
        ("get", "print an entry secret to stdout"),
        ("copy", "copy an entry secret to the clipboard"),
        ("delete", "delete an entry"),
    ):
        subparser = commands.add_parser(command, help=help_text)
        subparser.add_argument("name")

    commands.add_parser("list", help="list entry names")
    commands.add_parser("check", help="authenticate and validate the vault")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    path = args.vault.expanduser()

    try:
        if args.command == "init":
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with vault_lock(path):
                if path.exists():
                    msg = f"A vault already exists at {path}."
                    raise VaultError(msg)
                password = read_master_password(args, confirm=True)
                save_vault(path, {}, password)
            print(f"Created vault at {path}")
            return 0

        if args.command == "set":
            validate_name(args.name)
            if args.master_password_stdin and args.secret_stdin:
                msg = "Cannot read both passwords from the same stdin stream."
                raise VaultError(msg)

        if args.command in {"get", "copy", "delete"}:
            validate_name(args.name)

        with vault_lock(path):
            password = read_master_password(args)
            entries = load_vault(path, password)

            if args.command == "set":
                entries[args.name] = read_entry_secret(args)
                save_vault(path, entries, password)
                print("Entry saved.")
            elif args.command == "get":
                if args.name not in entries:
                    msg = "No entry with that name."
                    raise VaultError(msg)
                print(entries[args.name])
            elif args.command == "copy":
                if args.name not in entries:
                    msg = "No entry with that name."
                    raise VaultError(msg)
                copy_entry_to_clipboard(entries[args.name])
            elif args.command == "delete":
                if args.name not in entries:
                    msg = "No entry with that name."
                    raise VaultError(msg)
                del entries[args.name]
                save_vault(path, entries, password)
                print("Entry deleted.")
            elif args.command == "list":
                for name in sorted(entries):
                    print(name)
            elif args.command == "check":
                print(f"Vault OK: authenticated; {len(entries)} entr(ies).")

        return 0

    except (VaultError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
