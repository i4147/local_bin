#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: vault.py, a library module (no CLI) that
seals a JSON dict of secret entries into an authenticated encrypted blob
using Argon2id key derivation plus AES-256-GCM with a 52-byte header bound
as AAD.

PURPOSE & SCOPE
- Library only: seal/open round trips for password-protected secret stores;
  no __main__ block, no file I/O (functions operate on bytes/bytearrays).
- Optional import: pyperclip in a try/except ImportError that leaves
  pyperclip = None (part of the import surface, unused here).
- Heavy deps imported lazily inside the functions that need them:
  argon2.low_level (Type, hash_secret_raw), cryptography AESGCM, and
  cryptography.exceptions.InvalidTag.

WIRE FORMAT
- MAGIC: bytes = b'VLT1FMT\x00' (8 bytes); FORMAT_VERSION = 1;
  CIPHER_AES_256_GCM = 1; KDF_ARGON2ID = 1.
- HEADER_STRUCT = struct.Struct('>8sBBBBIII16s12s'); HEADER_SIZE =
  HEADER_STRUCT.size (52); SALT_LEN = 16; NONCE_LEN = 12; KEY_LEN = 32.
- Header fields in pack order: magic, version, cipher_id, kdf_id, reserved
  byte (always 0), time_cost, memory_cost, parallelism (three uint32), salt
  (16 bytes), nonce (12 bytes), all big-endian.
- Blob layout: 52-byte header (also the AEAD AAD) followed by the AES-GCM
  ciphertext (which embeds the 16-byte tag).
- KDF defaults (OWASP 2024+ baseline, at least 64 MiB and 3 iterations):
  DEFAULT_TIME_COST = 3, DEFAULT_MEMORY_COST = 65536 (64 MiB in KiB),
  DEFAULT_PARALLELISM = 4. DoS guards for malicious headers:
  MAX_MEMORY_COST = 1024 * 1024, MAX_TIME_COST = 20, MAX_PARALLELISM = 16.
- CLIPBOARD_CLEAR_SECONDS = 20 (exported constant for CLI consumers).
- Plaintext payload: json.dumps({'v': 1, 'entries': entries},
  separators=(',', ':')) encoded utf-8.

PUBLIC INTERFACE
- Exceptions: VaultError(Exception) base; VaultCorruptError(VaultError) for
  header parsing, magic, and size validation; VaultAuthError(VaultError)
  for AEAD authentication failures.
- zero_bytearray(buf: bytearray | None) -> None: no-op on None; otherwise
  overwrite every index of the buffer with 0.
- derive_key_argon2id(password: bytearray, salt: bytes, time_cost: int,
  memory_cost: int, parallelism: int) -> bytearray: validate 1 <=
  time_cost <= MAX_TIME_COST, 8192 <= memory_cost <= MAX_MEMORY_COST, 1 <=
  parallelism <= MAX_PARALLELISM (in that order), each violation raising
  VaultCorruptError with f'Unacceptable Argon2 <param>: <value>'; then
  hash_secret_raw(secret=bytes(password), salt=salt, time_cost=time_cost,
  memory_cost=memory_cost, parallelism=parallelism, hash_len=KEY_LEN,
  type=Type.ID), returned as a bytearray.
- VaultHeader, a frozen slots dataclass with fields version =
  FORMAT_VERSION, cipher_id = CIPHER_AES_256_GCM, kdf_id = KDF_ARGON2ID,
  time_cost = DEFAULT_TIME_COST, memory_cost = DEFAULT_MEMORY_COST,
  parallelism = DEFAULT_PARALLELISM, salt = dataclasses.field(
  default_factory=lambda: secrets.token_bytes(SALT_LEN)), nonce = likewise
  with NONCE_LEN. pack(self) -> bytes validates salt and nonce lengths
  (VaultCorruptError 'Invalid salt or nonce length.') and packs with
  reserved byte 0. Classmethod unpack(cls, data: bytes) -> VaultHeader
  validates, in order: len(data) < 52 -> 'File truncated: shorter than
  52-byte header.'; bad magic -> 'Invalid vault magic bytes.'; version != 1
  -> f'Unsupported vault format version: {version}'; cipher_id != 1 ->
  f'Unsupported cipher ID: {cipher_id}'; kdf_id != 1 -> f'Unsupported KDF
  ID: {kdf_id}'; reserved != 0 -> 'Non-zero reserved byte in vault header.'
  (all VaultCorruptError).
- seal_vault(entries: dict[str, dict[str, Any]], password: bytearray, *,
  time_cost: int = DEFAULT_TIME_COST, memory_cost: int =
  DEFAULT_MEMORY_COST, parallelism: int = DEFAULT_PARALLELISM) -> bytes:
  build a VaultHeader with the given KDF params (fresh random salt and
  nonce); aad = header.pack(); plaintext = the JSON payload as a bytearray;
  derive the key; return aad + AESGCM(bytes(key)).encrypt(header.nonce,
  bytes(plaintext), aad); finally zero the key and plaintext buffers.
- open_vault(blob: bytes, password: bytearray) -> tuple[VaultHeader,
  dict[str, dict[str, Any]]]: unpack the header; aad = blob[:HEADER_SIZE],
  ciphertext = blob[HEADER_SIZE:]; fewer than 16 bytes of ciphertext ->
  VaultCorruptError 'File truncated: missing AES-GCM authentication tag.';
  derive the key; decrypt with header.nonce and aad; InvalidTag ->
  VaultAuthError 'Authentication failed: wrong master password or tampered
  vault.' raised from the original; json.loads of the utf-8 plaintext must
  give a dict whose 'entries' is a dict, else VaultCorruptError 'Decrypted
  payload has invalid schema.'; return (header, payload['entries']);
  finally zero only the key buffer.

ARCHITECTURE & ALGORITHMS
- Encrypt-then-authenticate with AES-256-GCM; the full header is the AAD so
  any header tampering (including KDF parameter downgrade) fails
  authentication.
- Argon2id, hash_len 32; KDF parameters travel in the header and are
  clamped to the MAX_* bounds before use.
- Memory hygiene: key and plaintext live in bytearray buffers wiped via
  zero_bytearray in finally blocks.

EDGE CASES & ERROR HANDLING
- Truncated blobs, wrong magic, unknown version/cipher/kdf ids, and a
  non-zero reserved byte raise VaultCorruptError before any crypto runs.
- Wrong password and tampered ciphertext or tag both surface as
  VaultAuthError, distinct from corruption.
- seal_vault never mutates the caller's entries dict; serialization is
  compact (separators(',', ':')).

NON-FUNCTIONAL
- Salt and nonce come from secrets.token_bytes, fresh per seal call, so
  sealing the same data twice yields different blobs. No global state; no
  CLI entry point."""

from __future__ import annotations
import dataclasses
import json
import secrets
import struct
from typing import Any


try:
    import pyperclip
except ImportError:
    pyperclip = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Wire Format Constants & Exceptions
# ---------------------------------------------------------------------------

MAGIC: bytes = b"VLT1FMT\x00"
FORMAT_VERSION: int = 1
CIPHER_AES_256_GCM: int = 1
KDF_ARGON2ID: int = 1

HEADER_STRUCT = struct.Struct(">8sBBBBIII16s12s")
HEADER_SIZE = HEADER_STRUCT.size  # 52 bytes
SALT_LEN: int = 16
NONCE_LEN: int = 12
KEY_LEN: int = 32  # 256-bit key

# Calibrated Argon2id defaults (OWASP 2024+ baseline: >= 64 MiB, 3 iterations)
DEFAULT_TIME_COST: int = 3
DEFAULT_MEMORY_COST: int = 65536  # 64 MiB in KiB
DEFAULT_PARALLELISM: int = 4

# Hard safety bounds to prevent DoS via malicious header parameters
MAX_MEMORY_COST: int = 1024 * 1024  # 1 GiB
MAX_TIME_COST: int = 20
MAX_PARALLELISM: int = 16

CLIPBOARD_CLEAR_SECONDS: int = 20


class VaultError(Exception):
    """Base error for vault format and operations."""


class VaultCorruptError(VaultError):
    """Raised when header parsing, magic bytes, or file size validation fails."""


class VaultAuthError(VaultError):
    """Raised when AEAD authentication fails (wrong password or tampered file)."""


# ---------------------------------------------------------------------------
# Memory Hygiene Utilities
# ---------------------------------------------------------------------------


def zero_bytearray(buf: bytearray | None) -> None:
    """Best-effort overwrite of mutable bytearray buffer in-place."""
    if buf is None:
        return
    for i in range(len(buf)):
        buf[i] = 0


def derive_key_argon2id(
    password: bytearray, salt: bytes, time_cost: int, memory_cost: int, parallelism: int
) -> bytearray:
    """Derive a 32-byte key using Argon2id into a mutable bytearray."""
    from argon2.low_level import Type, hash_secret_raw

    if not (1 <= time_cost <= MAX_TIME_COST):
        msg = f"Unacceptable Argon2 time_cost: {time_cost}"
        raise VaultCorruptError(msg)
    if not (8192 <= memory_cost <= MAX_MEMORY_COST):
        msg = f"Unacceptable Argon2 memory_cost: {memory_cost}"
        raise VaultCorruptError(msg)
    if not (1 <= parallelism <= MAX_PARALLELISM):
        msg = f"Unacceptable Argon2 parallelism: {parallelism}"
        raise VaultCorruptError(msg)

    raw = hash_secret_raw(
        secret=bytes(password),
        salt=salt,
        time_cost=time_cost,
        memory_cost=memory_cost,
        parallelism=parallelism,
        hash_len=KEY_LEN,
        type=Type.ID,
    )
    return bytearray(raw)


# ---------------------------------------------------------------------------
# Vault Format (`vault-format` Component)
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True, slots=True)
class VaultHeader:
    version: int = FORMAT_VERSION
    cipher_id: int = CIPHER_AES_256_GCM
    kdf_id: int = KDF_ARGON2ID
    time_cost: int = DEFAULT_TIME_COST
    memory_cost: int = DEFAULT_MEMORY_COST
    parallelism: int = DEFAULT_PARALLELISM
    salt: bytes = dataclasses.field(default_factory=lambda: secrets.token_bytes(SALT_LEN))
    nonce: bytes = dataclasses.field(default_factory=lambda: secrets.token_bytes(NONCE_LEN))

    def pack(self) -> bytes:
        if len(self.salt) != SALT_LEN or len(self.nonce) != NONCE_LEN:
            msg = "Invalid salt or nonce length."
            raise VaultCorruptError(msg)
        # reserved
        return HEADER_STRUCT.pack(
            MAGIC,
            self.version,
            self.cipher_id,
            self.kdf_id,
            0,
            self.time_cost,
            self.memory_cost,
            self.parallelism,
            self.salt,
            self.nonce,
        )

    @classmethod
    def unpack(cls, data: bytes) -> VaultHeader:
        if len(data) < HEADER_SIZE:
            msg = "File truncated: shorter than 52-byte header."
            raise VaultCorruptError(msg)
        magic, version, cipher_id, kdf_id, reserved, time_cost, memory_cost, parallelism, salt, nonce = (
            HEADER_STRUCT.unpack(data[:HEADER_SIZE])
        )

        if magic != MAGIC:
            msg = "Invalid vault magic bytes."
            raise VaultCorruptError(msg)
        if version != FORMAT_VERSION:
            msg = f"Unsupported vault format version: {version}"
            raise VaultCorruptError(msg)
        if cipher_id != CIPHER_AES_256_GCM:
            msg = f"Unsupported cipher ID: {cipher_id}"
            raise VaultCorruptError(msg)
        if kdf_id != KDF_ARGON2ID:
            msg = f"Unsupported KDF ID: {kdf_id}"
            raise VaultCorruptError(msg)
        if reserved != 0:
            msg = "Non-zero reserved byte in vault header."
            raise VaultCorruptError(msg)

        return cls(
            version=version,
            cipher_id=cipher_id,
            kdf_id=kdf_id,
            time_cost=time_cost,
            memory_cost=memory_cost,
            parallelism=parallelism,
            salt=salt,
            nonce=nonce,
        )


def seal_vault(
    entries: dict[str, dict[str, Any]],
    password: bytearray,
    *,
    time_cost: int = DEFAULT_TIME_COST,
    memory_cost: int = DEFAULT_MEMORY_COST,
    parallelism: int = DEFAULT_PARALLELISM,
) -> bytes:
    """Serialize and encrypt entries with full header bound as AEAD AAD."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    header = VaultHeader(time_cost=time_cost, memory_cost=memory_cost, parallelism=parallelism)
    aad = header.pack()
    plaintext = bytearray(json.dumps({"v": 1, "entries": entries}, separators=(",", ":")).encode("utf-8"))
    key: bytearray | None = None

    try:
        key = derive_key_argon2id(
            password=password,
            salt=header.salt,
            time_cost=header.time_cost,
            memory_cost=header.memory_cost,
            parallelism=header.parallelism,
        )
        aesgcm = AESGCM(bytes(key))
        ciphertext = aesgcm.encrypt(header.nonce, bytes(plaintext), aad)
        return aad + ciphertext
    finally:
        zero_bytearray(key)
        zero_bytearray(plaintext)


def open_vault(blob: bytes, password: bytearray) -> tuple[VaultHeader, dict[str, dict[str, Any]]]:
    """Verify header AAD, authenticate GCM tag, and return header + entries."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    header = VaultHeader.unpack(blob)
    aad = blob[:HEADER_SIZE]
    ciphertext = blob[HEADER_SIZE:]

    if len(ciphertext) < 16:
        msg = "File truncated: missing AES-GCM authentication tag."
        raise VaultCorruptError(msg)

    key: bytearray | None = None
    plaintext: bytearray | None = None
    try:
        key = derive_key_argon2id(
            password=password,
            salt=header.salt,
            time_cost=header.time_cost,
            memory_cost=header.memory_cost,
            parallelism=header.parallelism,
        )
        aesgcm = AESGCM(bytes(key))
        try:
            plaintext = bytearray(aesgcm.decrypt(header.nonce, ciphertext, aad))
        except InvalidTag as exc:
            msg = "Authentication failed: wrong master password or tampered vault."
            raise VaultAuthError(msg) from exc

        payload = json.loads(plaintext.decode("utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("entries"), dict):
            msg = "Decrypted payload has invalid schema."
            raise VaultCorruptError(msg)
        return header, payload["entries"]
    finally:
        zero_bytearray(key)
