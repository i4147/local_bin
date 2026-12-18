#!/data/data/com.termux/files/usr/bin/env python
"""Compare the structure and contents of two tar, zip, or directory inputs."""

from __future__ import annotations
import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys
import tarfile
from typing import BinaryIO
import zipfile


BUFFER_SIZE: int = 1024 * 1024
DEFAULT_IGNORES: list[str] = [
    "*.pyc",
    "**/*.pyc",
    ".DS_Store",
    "**/.DS_Store",
    "__pycache__",
    "**/__pycache__/**",
    "*.dist-info/RECORD",
    "**/*.dist-info/RECORD",
]


class ArchdiffError(Exception):
    """An input archive could not be read or compared."""


@dataclass
class Entry:
    name: str
    kind: str
    size: int
    digest: str | None = None
    mode: int | None = None
    mtime: float | None = None
    uid: int | None = None
    gid: int | None = None


def hash_stream(stream: BinaryIO) -> tuple[int, str]:
    digest = hashlib.blake2b()
    size = 0
    while chunk := stream.read(BUFFER_SIZE):
        size += len(chunk)
        digest.update(chunk)
    return size, digest.hexdigest()


def normalize_name(name: str) -> str:
    """Normalize archive paths without resolving or extracting them."""
    name = name.replace("\\", "/")
    while name.startswith("./"):
        name = name[2:]
    return str(PurePosixPath(name))


def matches_pattern(name: str, pattern: str) -> bool:
    """Match a path, also allowing a directory pattern to match its descendants."""
    candidates = [name]
    parts = name.split("/")
    candidates.extend("/".join(parts[:i]) for i in range(1, len(parts)))
    return any(fnmatch.fnmatchcase(candidate, pattern) for candidate in candidates)


def included(name: str, only: list[str], ignore: list[str]) -> bool:
    if only and not any(matches_pattern(name, pattern) for pattern in only):
        return False
    return not any(matches_pattern(name, pattern) for pattern in ignore)


def set_entry(entries: dict[str, Entry], duplicates: list[str], entry: Entry) -> None:
    if entry.name in entries:
        duplicates.append(entry.name)
    # Both tar and zip readers use the final occurrence of a duplicate name.
    entries[entry.name] = entry


def tar_description(path: Path) -> str:
    try:
        with path.open("rb") as stream:
            magic = stream.read(6)
    except OSError:
        magic = b""
    if magic.startswith(b"\x1f\x8b"):
        return "tar.gz (gzip)"
    if magic.startswith(b"BZh"):
        return "tar.bz2 (bzip2)"
    if magic.startswith(b"\xfd7zXZ\x00"):
        return "tar.xz (xz)"
    return "tar"


def zip_kind(info: zipfile.ZipInfo) -> str:
    mode = (info.external_attr >> 16) & 0xFFFF
    if stat.S_ISLNK(mode):
        return "symlink"
    return "file"


def read_zip_entry(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> Entry:
    name = normalize_name(info.filename)
    if info.flag_bits & 0x1:
        raise ArchdiffError(f"encrypted zip entry is not supported: {name}")
    kind = zip_kind(info)
    mode_value = (info.external_attr >> 16) & 0xFFFF
    mode = stat.S_IMODE(mode_value) if mode_value else None
    when = datetime(*info.date_time, tzinfo=timezone.utc).timestamp()

    try:
        with archive.open(info, "r") as stream:
            size, digest = hash_stream(stream)
    except (RuntimeError, OSError, zipfile.BadZipFile) as exc:
        raise ArchdiffError(f"could not read zip entry {name!r}: {exc}") from exc

    return Entry(name, kind, size, digest, mode, when)


def collect_zip(path: Path, only: list[str], ignore: list[str]) -> tuple[dict[str, Entry], list[str], str]:
    entries: dict[str, Entry] = {}
    duplicates: list[str] = []
    try:
        with zipfile.ZipFile(path) as archive:
            selected: dict[str, zipfile.ZipInfo] = {}
            for info in archive.infolist():
                name = normalize_name(info.filename)
                if info.is_dir() or not included(name, only, ignore):
                    continue
                if name in selected:
                    duplicates.append(name)
                selected[name] = info

            # Hash only the final occurrence; that is the effective entry.
            for info in selected.values():
                set_entry(entries, [], read_zip_entry(archive, info))
    except ArchdiffError:
        raise
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
        raise ArchdiffError(f"cannot read zip archive {path}: {exc}") from exc
    return entries, duplicates, "zip"


def collect_tar(path: Path, only: list[str], ignore: list[str]) -> tuple[dict[str, Entry], list[str], str]:
    entries: dict[str, Entry] = {}
    duplicates: list[str] = []
    try:
        with tarfile.open(path, mode="r:*") as archive:
            selected: dict[str, tarfile.TarInfo] = {}
            for member in archive:
                name = normalize_name(member.name)
                if member.isdir() or not included(name, only, ignore):
                    continue
                if name in selected:
                    duplicates.append(name)
                selected[name] = member

            for name, member in selected.items():
                if member.issym():
                    target = member.linkname.encode("utf-8", errors="surrogateescape")
                    entry = Entry(
                        name,
                        "symlink",
                        len(target),
                        hashlib.blake2b(target).hexdigest(),
                        member.mode,
                        member.mtime,
                        member.uid,
                        member.gid,
                    )
                elif member.isfile():
                    stream = archive.extractfile(member)
                    if stream is None:
                        raise ArchdiffError(f"could not read tar entry {name!r}")
                    with stream:
                        size, digest = hash_stream(stream)
                    entry = Entry(
                        name,
                        "file",
                        size,
                        digest,
                        member.mode,
                        member.mtime,
                        member.uid,
                        member.gid,
                    )
                else:
                    # Preserve structural differences for hardlinks and other
                    # special entries; their payloads are not regular file data.
                    entry = Entry(
                        name,
                        "other",
                        member.size,
                        None,
                        member.mode,
                        member.mtime,
                        member.uid,
                        member.gid,
                    )
                entries[name] = entry
    except ArchdiffError:
        raise
    except (OSError, tarfile.TarError, EOFError) as exc:
        raise ArchdiffError(f"cannot read tar archive {path}: {exc}") from exc
    return entries, duplicates, tar_description(path)


def collect_directory(path: Path, only: list[str], ignore: list[str]) -> tuple[dict[str, Entry], list[str], str]:
    entries: dict[str, Entry] = {}
    try:
        for root, dirs, files in os.walk(path, followlinks=False):
            root_path = Path(root)
            # os.walk lists symlinked directories in dirs but does not follow
            # them with followlinks=False. Record them as entries and prune.
            kept_dirs: list[str] = []
            for dirname in dirs:
                full_path = root_path / dirname
                relative = normalize_name(full_path.relative_to(path).as_posix())
                if full_path.is_symlink():
                    if included(relative, only, ignore):
                        entries[relative] = read_directory_entry(full_path, relative)
                else:
                    kept_dirs.append(dirname)
            dirs[:] = kept_dirs

            for filename in files:
                full_path = root_path / filename
                relative = normalize_name(full_path.relative_to(path).as_posix())
                if not included(relative, only, ignore):
                    continue
                entries[relative] = read_directory_entry(full_path, relative)
    except OSError as exc:
        raise ArchdiffError(f"cannot read directory {path}: {exc}") from exc
    return entries, [], "directory"


def read_directory_entry(path: Path, name: str) -> Entry:
    try:
        info = path.lstat()
        mode = stat.S_IMODE(info.st_mode)
        mtime = info.st_mtime
        uid = getattr(info, "st_uid", None)
        gid = getattr(info, "st_gid", None)
        if stat.S_ISLNK(info.st_mode):
            target = os.readlink(path).encode("utf-8", errors="surrogateescape")
            return Entry(name, "symlink", len(target), hashlib.blake2b(target).hexdigest(), mode, mtime, uid, gid)
        if stat.S_ISREG(info.st_mode):
            with path.open("rb") as stream:
                size, digest = hash_stream(stream)
            return Entry(name, "file", size, digest, mode, mtime, uid, gid)
        return Entry(name, "other", info.st_size, None, mode, mtime, uid, gid)
    except OSError as exc:
        raise ArchdiffError(f"cannot read entry {path}: {exc}") from exc


def common_prefix(entries: dict[str, Entry]) -> str | None:
    """Return a single shared top-level directory, if every path is beneath it."""
    if not entries:
        return None
    first_parts = [name.split("/") for name in entries]
    if any(len(parts) < 2 for parts in first_parts):
        return None
    roots = {parts[0] for parts in first_parts}
    return next(iter(roots)) if len(roots) == 1 else None


def strip_prefix(entries: dict[str, Entry], prefix: str) -> dict[str, Entry]:
    result: dict[str, Entry] = {}
    for name, entry in entries.items():
        new_name = name[len(prefix) + 1 :]
        result[new_name] = Entry(
            new_name,
            entry.kind,
            entry.size,
            entry.digest,
            entry.mode,
            entry.mtime,
            entry.uid,
            entry.gid,
        )
    return result


def display_time(value: float | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def compare(
    a: dict[str, Entry],
    b: dict[str, Entry],
    *,
    size_only: bool,
    no_hash: bool,
    modes: bool,
    times: bool,
    owners: bool,
    zip_tolerance: bool,
) -> dict:
    only_a = sorted(a.keys() - b.keys())
    only_b = sorted(b.keys() - a.keys())
    changed: list[dict] = []
    mode_diffs: list[dict] = []
    time_diffs: list[dict] = []
    owner_diffs: list[dict] = []
    identical = 0
    same_size_unverified = 0

    for name in sorted(a.keys() & b.keys()):
        left, right = a[name], b[name]
        differences: list[str] = []
        if left.kind != right.kind:
            differences.append("type")
        elif left.kind in ("file", "symlink"):
            if left.size != right.size:
                differences.append("size")
            elif no_hash:
                same_size_unverified += 1
            elif not size_only and left.digest != right.digest:
                differences.append("content")
            elif size_only:
                same_size_unverified += 1
            else:
                identical += 1

        if differences:
            changed.append({
                "name": name,
                "differences": differences,
                "a": asdict(left),
                "b": asdict(right),
            })

        if modes and left.mode is not None and right.mode is not None and left.mode != right.mode:
            mode_diffs.append({"name": name, "a": f"{left.mode:04o}", "b": f"{right.mode:04o}"})

        if times and left.mtime is not None and right.mtime is not None:
            delta = abs(left.mtime - right.mtime)
            tolerance = 2.0 if zip_tolerance else 0.0
            if delta > tolerance:
                time_diffs.append({
                    "name": name,
                    "a": display_time(left.mtime),
                    "b": display_time(right.mtime),
                })

        if (
            owners
            and left.uid is not None
            and right.uid is not None
            and (left.uid != right.uid or left.gid != right.gid)
        ):
            owner_diffs.append({
                "name": name,
                "a": {"uid": left.uid, "gid": left.gid},
                "b": {"uid": right.uid, "gid": right.gid},
            })

    return {
        "only_in_a": only_a,
        "only_in_b": only_b,
        "changed": changed,
        "mode_differences": mode_diffs,
        "time_differences": time_diffs,
        "owner_differences": owner_diffs,
        "identical": identical,
        "same_size_unverified": same_size_unverified,
    }


def short_list(names: list[str], limit: int = 10) -> str:
    shown = ", ".join(names[:limit])
    if len(names) > limit:
        shown += f", … (+{len(names) - limit} more)"
    return shown


def text_report(
    result: dict,
    label_a: str,
    label_b: str,
    fmt_a: str,
    fmt_b: str,
    dup_a: list[str],
    dup_b: list[str],
    normalized: dict[str, str],
    size_only: bool,
    no_hash: bool,
) -> None:
    print(
        f"FORMAT   {fmt_a} ({len(result['only_in_a']) + result['identical'] + len(result['changed'])} entries)"
        f"  vs  {fmt_b} ({len(result['only_in_b']) + result['identical'] + len(result['changed'])} entries)"
    )
    if normalized:
        print("NORMALIZE " + ", ".join(f"{key}: stripped {value!r}" for key, value in normalized.items()))
    if result["identical"]:
        print(f"IDENTICAL   {result['identical']} files (byte-for-byte)")
    if result["same_size_unverified"]:
        label = "same size (content not verified)"
        if size_only:
            label = "same size (size-only)"
        if no_hash:
            label = "same size (hashing disabled)"
        print(f"UNVERIFIED  {result['same_size_unverified']} files ({label})")
    if result["changed"]:
        print(f"CHANGED     {len(result['changed'])}")
        for item in result["changed"][:10]:
            left, right = item["a"], item["b"]
            summary = ", ".join(item["differences"])
            print(f"  {item['name']}  ({left['size']} B → {right['size']} B; {summary})")
    if result["only_in_a"]:
        print(f"ONLY IN A   {len(result['only_in_a'])}  {short_list(result['only_in_a'])}")
    if result["only_in_b"]:
        print(f"ONLY IN B   {len(result['only_in_b'])}  {short_list(result['only_in_b'])}")
    for title, key in (
        ("MODE", "mode_differences"),
        ("TIME", "time_differences"),
        ("OWNER", "owner_differences"),
    ):
        items = result[key]
        if items:
            print(f"{title}        {len(items)}")
            for item in items[:10]:
                print(f"  {item['name']}: {item['a']} → {item['b']}")
    if dup_a:
        print(f"DUPLICATES A {len(dup_a)}  {short_list(sorted(dup_a))}")
    if dup_b:
        print(f"DUPLICATES B {len(dup_b)}  {short_list(sorted(dup_b))}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="archdiff",
        description="Compare files and selected metadata in two archives or directories.",
    )
    parser.add_argument("a", help="first tar, zip, or directory")
    parser.add_argument("b", help="second tar, zip, or directory")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true", help="output JSON")
    output.add_argument("--format", choices=("text", "json"), help="output format")
    parser.add_argument("--size-only", action="store_true", help="compare sizes, not file hashes")
    parser.add_argument("--no-hash", action="store_true", help="compare names, types, and sizes only")
    parser.add_argument("--modes", action="store_true", help="compare permission modes")
    parser.add_argument("--times", action="store_true", help="compare modification times")
    parser.add_argument("--owners", action="store_true", help="compare uid/gid where available")
    parser.add_argument(
        "--only", action="append", default=[], metavar="GLOB", help="include matching paths; may be repeated"
    )
    parser.add_argument(
        "--ignore", action="append", default=[], metavar="GLOB", help="ignore matching paths; may be repeated"
    )
    parser.add_argument("--no-normalize-prefix", action="store_true", help="do not strip a shared top-level directory")
    parser.add_argument(
        "--exit-zero", action="store_true", help="return 0 for differences (input errors still return 2)"
    )
    parser.add_argument("--external", action="store_true", help="delegate unsupported input formats to diffoscope")
    return parser.parse_args()


def collect(path: Path, only: list[str], ignore: list[str]):
    if path.is_dir():
        return collect_directory(path, only, ignore)
    if not path.is_file():
        raise ArchdiffError(f"input does not exist or is not a regular file/directory: {path}")
    if zipfile.is_zipfile(path):
        return collect_zip(path, only, ignore)
    try:
        if tarfile.is_tarfile(path):
            return collect_tar(path, only, ignore)
    except (OSError, tarfile.TarError):
        pass
    raise ArchdiffError(f"unsupported input format: {path} (supported: tar, zip, directory)")


def main() -> int:
    args = parse_args()
    path_a, path_b = Path(args.a), Path(args.b)
    ignores = DEFAULT_IGNORES + args.ignore

    try:
        a, duplicates_a, fmt_a = collect(path_a, args.only, ignores)
        b, duplicates_b, fmt_b = collect(path_b, args.only, ignores)
    except ArchdiffError as exc:
        if args.external:
            try:
                return subprocess.run(["diffoscope", args.a, args.b], check=False).returncode
            except FileNotFoundError:
                print(f"archdiff: {exc}; diffoscope is not installed", file=sys.stderr)
                return 2
        print(f"archdiff: {exc}. Use --external to delegate to diffoscope.", file=sys.stderr)
        return 2

    normalized: dict[str, str] = {}
    if not args.no_normalize_prefix:
        prefix_a, prefix_b = common_prefix(a), common_prefix(b)
        if prefix_a:
            a = strip_prefix(a, prefix_a)
            normalized["a"] = prefix_a
        if prefix_b:
            b = strip_prefix(b, prefix_b)
            normalized["b"] = prefix_b

    result = compare(
        a,
        b,
        size_only=args.size_only,
        no_hash=args.no_hash,
        modes=args.modes,
        times=args.times,
        owners=args.owners,
        zip_tolerance=(fmt_a == "zip" or fmt_b == "zip"),
    )
    different = any((
        result["only_in_a"],
        result["only_in_b"],
        result["changed"],
        result["mode_differences"],
        result["time_differences"],
        result["owner_differences"],
        duplicates_a,
        duplicates_b,
        result["same_size_unverified"],
    ))

    output_format = "json" if args.json else (args.format or "text")
    if output_format == "json":
        print(
            json.dumps(
                {
                    "a": str(path_a),
                    "b": str(path_b),
                    "format_a": fmt_a,
                    "format_b": fmt_b,
                    "normalized_prefixes": normalized,
                    "options": {
                        "size_only": args.size_only,
                        "no_hash": args.no_hash,
                        "modes": args.modes,
                        "times": args.times,
                        "owners": args.owners,
                    },
                    **result,
                    "duplicates_in_a": sorted(duplicates_a),
                    "duplicates_in_b": sorted(duplicates_b),
                    "different": different,
                },
                indent=2,
            )
        )
    else:
        text_report(
            result,
            str(path_a),
            str(path_b),
            fmt_a,
            fmt_b,
            duplicates_a,
            duplicates_b,
            normalized,
            args.size_only,
            args.no_hash,
        )

    if args.exit_zero:
        return 0
    return 1 if different else 0


if __name__ == "__main__":
    raise SystemExit(main())
