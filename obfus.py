#!/data/data/com.termux/files/usr/bin/env python
import base64
import gzip
import lzma
import marshal
import os
import sys
import zlib

# ---------------------------------------------------------------------------
# Optional third-party compressors (all pip-installable, none stdlib)
# ---------------------------------------------------------------------------

try:
    import zstandard as _zstd
    _HAS_ZSTD = True
except ImportError:
    _HAS_ZSTD = False

try:
    import brotli as _brotli
    _HAS_BROTLI = True
except ImportError:
    _HAS_BROTLI = False

try:
    import lz4.frame as _lz4
    _HAS_LZ4 = True
except ImportError:
    _HAS_LZ4 = False

try:
    import py7zr as _py7zr
    _HAS_PY7ZR = True
except ImportError:
    _HAS_PY7ZR = False


# ---------------------------------------------------------------------------
# Individual compressors (bytes -> bytes)
# ---------------------------------------------------------------------------

def _zstd_compress(data):
    cctx = _zstd.ZstdCompressor(level=19)  # 19 = high ratio, ~zstd's "extreme"
    return cctx.compress(data)

def _zstd_decompress(data):
    return _zstd.ZstdDecompressor().decompress(data)


def _brotli_compress(data):
    return _brotli.compress(data, quality=11)  # 11 = max

def _brotli_decompress(data):
    return _brotli.decompress(data)


def _lz4_compress(data):
    # lz4 is fast-but-weak; high_compression mode helps ratio a bit
    return _lz4.compress(data, compression_level=12)

def _lz4_decompress(data):
    return _lz4.decompress(data)


def _7z_compress(data):
    """py7zr works on files, so round-trip through a temp file."""
    import tempfile
    with tempfile.NamedTemporaryFile(delete=False) as tmp_in:
        tmp_in.write(data)
        in_path = tmp_in.name
    out_path = in_path + ".7z"
    try:
        with _py7zr.SevenZipFile(out_path, "w") as z:
            z.write(in_path, arcname="d")
        with open(out_path, "rb") as f:
            return f.read()
    finally:
        for p in (in_path, out_path):
            if os.path.exists(p):
                os.remove(p)

def _7z_decompress(data):
    import tempfile
    with tempfile.NamedTemporaryFile(delete=False, suffix=".7z") as tmp:
        tmp.write(data)
        in_path = tmp.name
    out_dir = in_path + ".d"
    os.makedirs(out_dir, exist_ok=True)
    try:
        with _py7zr.SevenZipFile(in_path, "r") as z:
            z.extractall(out_dir)
        with open(os.path.join(out_dir, "d"), "rb") as f:
            return f.read()
    finally:
        for root, dirs, files in os.walk(out_dir, topdown=False):
            for fn in files:
                os.remove(os.path.join(root, fn))
            for dn in dirs:
                os.rmdir(os.path.join(root, dn))
        os.rmdir(out_dir)
        if os.path.exists(in_path):
            os.remove(in_path)


# Registry: name -> (compress_fn, decompress_fn, available)
_COMPRESSORS = {
    "gzip":   (lambda d: gzip.compress(d, compresslevel=9), gzip.decompress, True),
    "zlib":   (lambda d: zlib.compress(d, level=9),         zlib.decompress, True),
    "lzma":   (lambda d: lzma.compress(d, preset=9 | lzma.PRESET_EXTREME),
                                                             lzma.decompress, True),
    "zstd":   (_zstd_compress,   _zstd_decompress,   _HAS_ZSTD),
    "brotli": (_brotli_compress, _brotli_decompress, _HAS_BROTLI),
    "lz4":    (_lz4_compress,    _lz4_decompress,    _HAS_LZ4),
    "7z":     (_7z_compress,     _7z_decompress,     _HAS_PY7ZR),
}


# ---------------------------------------------------------------------------
# Pipeline execution
# ---------------------------------------------------------------------------

def _apply_pipeline(raw, pipeline, keep_marshal=True):
    """Apply a list of compressor names in order (weakest first)."""
    data = marshal.dumps(raw) if keep_marshal else raw
    for name in pipeline:
        fn = _COMPRESSORS[name][0]
        data = fn(data)
    return data


def _undo_pipeline(data, pipeline, keep_marshal=True):
    """Undo a pipeline — decompress in reverse order."""
    for name in reversed(pipeline):
        fn = _COMPRESSORS[name][1]
        data = fn(data)
    return marshal.loads(data) if keep_marshal else data


def _wrap_for_embedding(data):
    return base64.b64encode(data)[::-1]


def _unwrap_from_embedding(data):
    return base64.b64decode(data[::-1])


# ---------------------------------------------------------------------------
# Named pipelines
# ---------------------------------------------------------------------------

# Order: weakest -> strongest, so each stage can still find redundancy.
_PIPELINES = {
    # --- stdlib only ---
    "balanced":       ["gzip", "zlib", "lzma"],
    "best_size":      ["lzma"],
    "original":       ["gzip", "lzma", "zlib"],   # old ordering, for compat
    "binary":         ["lzma"],
    # --- with third-party, each used alone (best ratio-per-compressor) ---
    "zstd":           ["zstd"],
    "brotli":         ["brotli"],
    "lz4":            ["lz4"],
    "7z":             ["7z"],
    # --- chains that can win on mixed data ---
    "zstd+lzma":      ["zstd", "lzma"],
    "brotli+lzma":    ["brotli", "lzma"],
    "zstd+brotli":    ["zstd", "brotli"],
    "lz4+zstd":       ["lz4", "zstd"],
}


def _resolve_pipeline(name):
    if name not in _PIPELINES:
        raise SystemExit(f"Unknown pipeline: {name}\n"
                         f"Available: {', '.join(sorted(_PIPELINES))}")
    pipe = _PIPELINES[name]
    for c in pipe:
        if not _COMPRESSORS[c][2]:
            raise SystemExit(
                f"Pipeline '{name}' needs '{c}', which is not installed.\n"
                f"Install with: pip install {_pip_hint(c)}"
            )
    return pipe


def _pip_hint(name):
    return {
        "zstd":   "zstandard",
        "brotli": "brotli",
        "lz4":    "lz4",
        "7z":     "py7zr",
    }.get(name, name)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def encrypt_file(input_path, output_path, mode="balanced", embed=True):
    with open(input_path, "rb") as f:
        raw = f.read()

    pipe = _resolve_pipeline(mode)
    payload = _apply_pipeline(raw, pipe, keep_marshal=True)
    if embed:
        payload = _wrap_for_embedding(payload)

    with open(output_path, "wb") as f:
        f.write(payload)

    print(f"[{mode}{'+b64' if embed else ''}] '{input_path}' ({len(raw)} B) "
          f"-> '{output_path}' ({len(payload)} B, "
          f"{len(payload) / max(len(raw), 1):.2%})")


def decrypt_file(input_path, output_path, mode="balanced", embed=True):
    with open(input_path, "rb") as f:
        payload = f.read()

    if embed:
        payload = _unwrap_from_embedding(payload)

    pipe = _resolve_pipeline(mode)
    raw = _undo_pipeline(payload, pipe, keep_marshal=True)

    with open(output_path, "wb") as f:
        f.write(raw)

    print(f"[{mode}{'+b64' if embed else ''}] '{input_path}' ({len(payload)} B) "
          f"-> '{output_path}' ({len(raw)} B)")


def encrypt_to_string(input_path, mode="balanced", embed=True):
    with open(input_path, "rb") as f:
        raw = f.read()
    payload = _apply_pipeline(raw, _resolve_pipeline(mode), keep_marshal=True)
    return _wrap_for_embedding(payload) if embed else payload


def decrypt_string(encoded, mode="balanced", embed=True):
    if embed:
        encoded = _unwrap_from_embedding(encoded)
    return _undo_pipeline(encoded, _resolve_pipeline(mode), keep_marshal=True)


# ---------------------------------------------------------------------------
# Size-comparison harness
# ---------------------------------------------------------------------------

def compare_sizes(input_path):
    with open(input_path, "rb") as f:
        raw = f.read()

    candidates = [
        ("gzip",            ["gzip"],       True),
        ("zlib",            ["zlib"],       True),
        ("lzma",            ["lzma"],       True),
        ("gzip+zlib+lzma",  ["gzip", "zlib", "lzma"], True),
        ("gzip+lzma+zlib",  ["gzip", "lzma", "zlib"], True),  # old order
        ("zstd",            ["zstd"],       True),
        ("brotli",          ["brotli"],     True),
        ("lz4",             ["lz4"],        True),
        ("7z",              ["7z"],         True),
        ("zstd+lzma",       ["zstd", "lzma"], True),
        ("brotli+lzma",     ["brotli", "lzma"], True),
        ("zstd+brotli",     ["zstd", "brotli"], True),
        ("lz4+zstd",        ["lz4", "zstd"], True),
    ]

    # Filter out unavailable compressors
    rows = []
    for label, pipe, embed in candidates:
        if not all(_COMPRESSORS[c][2] for c in pipe):
            missing = [c for c in pipe if not _COMPRESSORS[c][2]]
            rows.append((label, None, f"missing: {', '.join(missing)}"))
            continue
        try:
            payload = _apply_pipeline(raw, pipe, keep_marshal=True)
            if embed:
                payload = _wrap_for_embedding(payload)
            size = len(payload)
            # Round-trip check
            check = _unwrap_from_embedding(payload) if embed else payload
            restored = _undo_pipeline(check, pipe, keep_marshal=True)
            ok = restored == raw
            rows.append((label, size, "OK" if ok else "FAIL"))
        except Exception as e:
            rows.append((label, None, f"error: {e}"))

    ok_sizes = [s for _, s, st in rows if s is not None and st == "OK"]
    baseline = min(ok_sizes) if ok_sizes else None

    print(f"\nInput: {input_path} ({len(raw)} bytes)")
    print(f"Available: {', '.join(c for c in _COMPRESSORS if _COMPRESSORS[c][2]) or 'none'}")
    print()
    print(f"{'Pipeline (+b64+rev)':<22} {'Bytes':>10} {'vs best':>9}  Status")
    print("-" * 62)

    for label, size, status in rows:
        if size is None:
            print(f"{label:<22} {'-':>10} {'-':>9}  {status}")
        else:
            ratio = size / baseline if baseline else float("nan")
            print(f"{label:<22} {size:>10} {ratio:>8.2%}  {status}")

    if baseline:
        print(f"\nSmallest: {baseline} bytes")
        if any(st == "FAIL" for _, _, st in rows):
            print("WARNING: some round-trips failed — do not trust those rows.")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _usage():
    pipes = ", ".join(sorted(_PIPELINES))
    print("Usage:")
    print("  python script.py encrypt <in> <out> --mode <pipeline> [--no-embed]")
    print("  python script.py decrypt <in> <out> --mode <pipeline> [--no-embed]")
    print("  python script.py compare <file>")
    print("  python script.py list")
    print()
    print(f"Pipelines: {pipes}")
    print(f"Available compressors: "
          f"{', '.join(c for c in _COMPRESSORS if _COMPRESSORS[c][2]) or 'none'}")


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        _usage()
        sys.exit(1)

    cmd = args[0]
    rest = args[1:]

    mode = "balanced"
    embed = True
    if "--mode" in rest:
        i = rest.index("--mode")
        mode = rest[i + 1]
        rest = rest[:i] + rest[i + 2:]
    if "--no-embed" in rest:
        embed = False
        rest.remove("--no-embed")

    if cmd == "encrypt":
        if len(rest) != 2:
            _usage(); sys.exit(1)
        encrypt_file(rest[0], rest[1], mode=mode, embed=embed)
    elif cmd == "decrypt":
        if len(rest) != 2:
            _usage(); sys.exit(1)
        decrypt_file(rest[0], rest[1], mode=mode, embed=embed)
    elif cmd == "compare":
        if len(rest) != 1:
            _usage(); sys.exit(1)
        compare_sizes(rest[0])
    elif cmd == "list":
        print("Compressors:")
        for name, (_, _, avail) in _COMPRESSORS.items():
            print(f"  {name:<8} {'available' if avail else 'NOT installed (pip install ' + _pip_hint(name) + ')'}")
        print("\nPipelines:")
        for name, pipe in _PIPELINES.items():
            ready = all(_COMPRESSORS[c][2] for c in pipe)
            print(f"  {name:<16} {' -> '.join(pipe):<28} {'ready' if ready else 'needs install'}")
    else:
        print(f"Unknown command: {cmd}")
        _usage()
        sys.exit(1)
