#!/data/data/com.termux/files/usr/bin/env python
"""
===============================================================================
WARNING: UN-AUDITED CRYPTOGRAPHIC PROTOTYPE — DO NOT USE FOR REAL SECRETS
===============================================================================
This file is an educational reference implementation of a versioned AEAD vault
format and CLI prototype. Because Python manages memory via garbage collection
and uses immutable `str` objects, master passwords and decrypted secrets can
persist in RAM, swap files, or core dumps. For real credentials, use audited
tools such as KeePassXC, `pass` (GPG + Git), or `age`.
===============================================================================

Vault Binary Wire Format Specification (v1):
+-------------------+--------+------------------------------------------------+

| Field             | Size   | Description                                    |
+-------------------+--------+------------------------------------------------+

| Magic             | 8 B    | ASCII b"VLT1FMT\x00"                           |
| Version           | 1 B    | uint8: 0x01                                    |
| Cipher ID         | 1 B    | uint8: 0x01 = AES-256-GCM                      |
| KDF ID            | 1 B    | uint8: 0x01 = Argon2id                         |
| Reserved          | 1 B    | uint8: 0x00 (must be zero)                     |
| Argon2 Time Cost  | 4 B    | uint32 big-endian (iterations)                 |
| Argon2 Mem Cost   | 4 B    | uint32 big-endian (KiB)                        |
| Argon2 Parallel   | 4 B    | uint32 big-endian (lanes/threads)              |
| Salt              | 16 B   | CSPRNG random bytes                            |
| Nonce             | 12 B   | CSPRNG random bytes (96-bit GCM nonce)         |
+-------------------+--------+------------------------------------------------+

| Total Header      | 52 B   | Authenticated in full as AEAD Associated Data  |
+-------------------+--------+------------------------------------------------+

| Ciphertext + Tag  | Var    | AES-256-GCM ciphertext + 16-byte GCM auth tag  |
+-------------------+--------+------------------------------------------------+
"""

from __future__ import annotations
import argparse
from contextlib import contextmanager
import dataclasses
import fcntl
import getpass
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterator

from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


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
    password: bytearray,
    salt: bytes,
    time_cost: int,
    memory_cost: int,
    parallelism: int,
) -> bytearray:
    """Derive a 32-byte key using Argon2id into a mutable bytearray."""
    if not (1 <= time_cost <= MAX_TIME_COST):
        raise VaultCorruptError(f"Unacceptable Argon2 time_cost: {time_cost}")
    if not (8192 <= memory_cost <= MAX_MEMORY_COST):
        raise VaultCorruptError(f"Unacceptable Argon2 memory_cost: {memory_cost}")
    if not (1 <= parallelism <= MAX_PARALLELISM):
        raise VaultCorruptError(f"Unacceptable Argon2 parallelism: {parallelism}")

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
            raise VaultCorruptError("Invalid salt or nonce length.")
        return HEADER_STRUCT.pack(
            MAGIC,
            self.version,
            self.cipher_id,
            self.kdf_id,
            0,  # reserved
            self.time_cost,
            self.memory_cost,
            self.parallelism,
            self.salt,
            self.nonce,
        )

    @classmethod
    def unpack(cls, data: bytes) -> VaultHeader:
        if len(data) < HEADER_SIZE:
            raise VaultCorruptError("File truncated: shorter than 52-byte header.")
        (
            magic,
            version,
            cipher_id,
            kdf_id,
            reserved,
            time_cost,
            memory_cost,
            parallelism,
            salt,
            nonce,
        ) = HEADER_STRUCT.unpack(data[:HEADER_SIZE])

        if magic != MAGIC:
            raise VaultCorruptError("Invalid vault magic bytes.")
        if version != FORMAT_VERSION:
            raise VaultCorruptError(f"Unsupported vault format version: {version}")
        if cipher_id != CIPHER_AES_256_GCM:
            raise VaultCorruptError(f"Unsupported cipher ID: {cipher_id}")
        if kdf_id != KDF_ARGON2ID:
            raise VaultCorruptError(f"Unsupported KDF ID: {kdf_id}")
        if reserved != 0:
            raise VaultCorruptError("Non-zero reserved byte in vault header.")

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
    header = VaultHeader(
        time_cost=time_cost,
        memory_cost=memory_cost,
        parallelism=parallelism,
    )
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
    header = VaultHeader.unpack(blob)
    aad = blob[:HEADER_SIZE]
    ciphertext = blob[HEADER_SIZE:]

    if len(ciphertext) < 16:
        raise VaultCorruptError("File truncated: missing AES-GCM authentication tag.")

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
            raise VaultAuthError("Authentication failed: wrong master password or tampered vault.") from exc

        payload = json.loads(plaintext.decode("utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("entries"), dict):
            raise VaultCorruptError("Decrypted payload has invalid schema.")
        return header, payload["entries"]
    finally:
        zero_bytearray(key)
