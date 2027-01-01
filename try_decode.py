#!/data/data/com.termux/files/usr/bin/env python
"""
auto_decrypt.py — iterative multi-layer decoder/unpacker.

Usage:
    python auto_decrypt.py <input_file> [output_file]

If output_file is omitted, writes to ./decrypted_result.py
"""

import sys
import os
import tempfile
import base64
import binascii
import codecs
import marshal
import quopri
import uu
import zlib
import bz2
import lzma

from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad

try:
    from ninjapy import ninja_decode
except ImportError:
    ninja_decode = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

AES_KEYS = [
    b"0123456789abcdef",
    b"0000000000000000",
    b"AES256Key-32Char",
    b"MySuperSecretKey",
    b"password12345678",
]


def _is_probably_text(blob: bytes) -> bool:
    """Heuristic: is this bytes object plausibly human-readable text/code?"""
    if not blob:
        return False
    # Allow UTF-8 and common control chars (tab, LF, CR)
    sample = blob[:4096]
    printable = sum(1 for b in sample if 32 <= b < 127 or b in (9, 10, 13))
    return printable / len(sample) > 0.85


def _looks_like_python(blob: bytes) -> bool:
    """Quick check whether blob looks like Python source or marshal code."""
    if not blob:
        return False
    # Python source
    try:
        src = blob.decode("utf-8")
    except UnicodeDecodeError:
        src = None
    if src:
        head = src.lstrip()
        if head.startswith(("import ", "from ", "def ", "class ", "#", "#!/")):
            return True
    # Marshal code object (starts with a known type byte)
    if len(blob) > 4 and blob[0] in (0x63, 0xE3):  # 'c' or code marker
        try:
            marshal.loads(blob)
            return True
        except Exception:
            pass
    return False


# ---------------------------------------------------------------------------
# Individual decoders — each returns bytes or None; never raises
# ---------------------------------------------------------------------------

def decode_base64(data: bytes):
    try:
        return base64.b64decode(data, validate=True)
    except Exception:
        return None


def decode_binascii(data: bytes):
    try:
        return binascii.a2b_base64(data)
    except Exception:
        return None


def decode_marshal(data: bytes):
    try:
        obj = marshal.loads(data)
        # Re-serialise if it's a code object so the chain can continue
        if hasattr(obj, "co_code"):
            return marshal.dumps(obj)
        if isinstance(obj, (bytes, bytearray)):
            return bytes(obj)
        return None
    except Exception:
        return None


def decode_zlib(data: bytes):
    try:
        return zlib.decompress(data)
    except Exception:
        return None


def decode_bz2(data: bytes):
    try:
        return bz2.decompress(data)
    except Exception:
        return None


def decode_lzma(data: bytes):
    try:
        return lzma.decompress(data)
    except Exception:
        return None


def decode_quopri(data: bytes):
    try:
        out = quopri.decodestring(data)
        return out if out != data else None
    except Exception:
        return None


def decode_unicode_escape(data: bytes):
    try:
        out = codecs.decode(data, "unicode_escape").encode("latin-1", "ignore")
        return out if out != data else None
    except Exception:
        return None


def decode_uu(data: bytes):
    try:
        with tempfile.TemporaryDirectory() as td:
            inp = os.path.join(td, "in.uu")
            out = os.path.join(td, "out.bin")
            with open(inp, "wb") as f:
                f.write(data)
            with open(inp, "rb") as fi, open(out, "wb") as fo:
                uu.decode(fi, fo)
            with open(out, "rb") as f:
                return f.read()
    except Exception:
        return None


def decode_ninjapy(data: bytes):
    if ninja_decode is None:
        return None
    try:
        out = ninja_decode(data)
        return out if isinstance(out, (bytes, bytearray)) and out != data else None
    except Exception:
        return None


def decode_aes(data: bytes):
    """Try the hardcoded key list across ECB and CBC (IV = first 16 bytes)."""
    for key in AES_KEYS:
        # ECB
        try:
            pt = unpad(AES.new(key, AES.MODE_ECB).decrypt(data), AES.block_size)
            if pt:
                return pt
        except Exception:
            pass
        # CBC with leading IV
        if len(data) > 32:
            try:
                iv, ct = data[:16], data[16:]
                pt = unpad(AES.new(key, AES.MODE_CBC, iv=iv).decrypt(ct),
                            AES.block_size)
                if pt:
                    return pt
            except Exception:
                pass
    return None


# Ordered list of (name, func). Order matters: strongest-signal decoders first.
DECODERS = [
    ("marshal",       decode_marshal),
    ("zlib",          decode_zlib),
    ("bz2",           decode_bz2),
    ("lzma",          decode_lzma),
    ("aes",           decode_aes),
    ("uu",            decode_uu),
    ("ninjapy",       decode_ninjapy),
    ("base64",        decode_base64),
    ("binascii",      decode_binascii),
    ("quopri",        decode_quopri),
    ("unicode-escape", decode_unicode_escape),
]


# ---------------------------------------------------------------------------
# Peeling logic
# ---------------------------------------------------------------------------

def try_one_layer(data: bytes):
    """
    Apply each decoder in order; return the FIRST result that is:
      - non-empty
      - different from input
      - plausibly text OR valid python

    Falls back to any non-empty differing result if no text-like result found.
    """
    fallback = None
    for name, fn in DECODERS:
        out = fn(data)
        if not out or out == data:
            continue
        if _looks_like_python(out) or _is_probably_text(out):
            return name, out
        if fallback is None:
            fallback = (name, out)
    return fallback if fallback else (None, None)


def auto_decrypt(data: bytes, max_layers: int = 20):
    methods = []
    current = data
    for _ in range(max_layers):
        name, nxt = try_one_layer(current)
        if nxt is None:
            break
        methods.append(name)
        current = nxt
        if _looks_like_python(current):
            # Good stopping point — we have something runnable/readable
            break
    return current, methods


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    if len(sys.argv) < 2:
        print("Usage: python auto_decrypt.py <input_file> [output_file]",
              file=sys.stderr)
        sys.exit(2)

    input_file = sys.argv[1]
    output_file = (sys.argv[2] if len(sys.argv) > 2
                   else os.path.join(os.getcwd(), "decrypted_result.py"))

    if not os.path.isfile(input_file):
        print(f"[!] Input not found: {input_file}", file=sys.stderr)
        sys.exit(1)

    with open(input_file, "rb") as f:
        data = f.read()

    if not data:
        print("[!] Input file is empty.", file=sys.stderr)
        sys.exit(1)

    result, methods = auto_decrypt(data)

    if not result or result == data:
        print("[✗] Could not decode anything.", file=sys.stderr)
        sys.exit(1)

    out_dir = os.path.dirname(os.path.abspath(output_file))
    os.makedirs(out_dir, exist_ok=True)

    with open(output_file, "wb") as f:
        f.write(b"# Decrypted by auto_decrypt\n")
        f.write(f"# Methods: {', '.join(methods) or 'none'}\n\n".encode())
        f.write(result)

    print(f"[✓] Layers applied: {', '.join(methods) or 'none'}")
    print(f"[✓] Wrote: {output_file}")


if __name__ == "__main__":
    main()
