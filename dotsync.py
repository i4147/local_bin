#!/data/data/com.termux/files/usr/bin/env python

"""
Audit and safely apply a plain dotfiles repository.

"""

from __future__ import annotations
import argparse
import contextlib
import difflib
from fnmatch import translate
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import time
from typing import TYPE_CHECKING, Any, Iterable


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


MANIFEST_NAME: str = ".dotsync.toml"
MAX_FILE_SIZE: int = 5 * 1024 * 1024
SKIP_DIRS: set[str] = {".cache", ".local/share", ".mozilla", ".config/google-chrome", ".config/chromium", "Library"}
SECRET_NAME_RE = re.compile(r"(?i)(token|secret|key|pass)")
TEMPLATE_RE = re.compile(r"\{\{\s*\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
PRIVATE_KEY_RE = re.compile(r"-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----", re.DOTALL)
WORD_RE = re.compile(r"\w+|[^\w\s]|\s+", re.UNICODE)


class DotSyncError(Exception):
    """Expected user-facing error."""


def expand_target(value: str, home: Path) -> Path:
    """Expand ~ and environment variables, then normalize the target path."""
    expanded = os.path.expandvars(os.path.expanduser(value))
    path = Path(expanded)
    if not path.is_absolute():
        path = home / path
    return path


def load_manifest(repo: Path) -> dict[str, dict[str, str]]:
    import tomllib

    path = repo / MANIFEST_NAME
    if not path.is_file():
        msg = f"Manifest not found: {path}"
        raise DotSyncError(msg)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        msg = f"Cannot read manifest {path}: {exc}"
        raise DotSyncError(msg) from exc

    entries = data.get("dotfiles")
    if not isinstance(entries, dict):
        msg = f"{path} must contain a [dotfiles] table"
        raise DotSyncError(msg)

    result: dict[str, dict[str, str]] = {}
    for source, config in entries.items():
        if not isinstance(config, dict):
            msg = f"Invalid manifest entry for {source!r}"
            raise DotSyncError(msg)
        target = config.get("target")
        mode = config.get("mode")
        if not isinstance(target, str) or mode not in {"symlink", "copy", "template"}:
            msg = f"{source!r} needs a string target and mode 'symlink', 'copy', or 'template'"
            raise DotSyncError(msg)
        rel = Path(source)
        if rel.is_absolute() or ".." in rel.parts:
            msg = f"Source must stay inside the repo: {source!r}"
            raise DotSyncError(msg)
        result[source] = {"target": target, "mode": mode}
    return result


def source_path(repo: Path, source: str) -> Path:
    """Resolve a manifest source and reject paths escaping the repository."""
    candidate = (repo / source).resolve()
    try:
        candidate.relative_to(repo.resolve())
    except ValueError as exc:
        msg = f"Source escapes the repository: {source}"
        raise DotSyncError(msg) from exc
    return candidate


def render_template(path: Path) -> bytes:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"Cannot render template {path}: {exc}"
        raise DotSyncError(msg) from exc

    values = {
        "hostname": os.uname().nodename if hasattr(os, "uname") else os.environ.get("COMPUTERNAME", ""),
        "home": str(Path.home()),
        "user": os.environ.get("USER", os.environ.get("USERNAME", "")),
    }

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in values:
            msg = f"Unsupported template variable {{ .{name} }} in {path}; supported: {', '.join(sorted(values))}"
            raise DotSyncError(msg)
        return values[name]

    return TEMPLATE_RE.sub(replace, text).encode("utf-8")


def expected_file_bytes(source: Path, mode: str) -> bytes:
    return render_template(source) if mode == "template" else source.read_bytes()


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 128), b""):
            digest.update(chunk)
    return digest.hexdigest()


def same_content(source: Path, target: Path, mode: str) -> bool:
    if source.is_dir():
        if not target.is_dir() or target.is_symlink():
            return False
        for item in _scandir_glob(source, "*", recursive=True):
            rel = item.relative_to(source)
            other = target / rel
            if item.is_symlink():
                if not other.is_symlink() or os.readlink(item) != os.readlink(other):
                    return False
            elif item.is_dir():
                if not other.is_dir() or other.is_symlink():
                    return False
            elif item.is_file():
                if not other.is_file() or other.is_symlink():
                    return False
                if item.stat().st_size != other.stat().st_size:
                    return False
                if mode == "template" and item.suffix == ".tmpl":
                    if render_template(item) != other.read_bytes():
                        return False
                elif file_digest(item) != file_digest(other):
                    return False
        # Also notice extra files at the destination.
        expected = {p.relative_to(source) for p in _scandir_glob(source, "*", recursive=True)}
        actual = {p.relative_to(target) for p in _scandir_glob(target, "*", recursive=True)}
        return expected == actual

    if not target.is_file() or target.is_symlink():
        return False
    if target.stat().st_size > MAX_FILE_SIZE:
        return False
    if mode == "template":
        return render_template(source) == target.read_bytes()
    if source.stat().st_size != target.stat().st_size:
        return False
    return file_digest(source) == file_digest(target)


def classify(repo: Path, home: Path, source: str, config: dict[str, str]) -> dict[str, Any]:
    source_file = source_path(repo, source)
    target = expand_target(config["target"], home)
    mode = config["mode"]

    if not source_file.exists():
        return {"source": source, "target": str(target), "state": "conflict", "detail": "repo source is missing"}

    if target.is_symlink():
        try:
            actual = target.resolve(strict=True)
        except (OSError, RuntimeError):
            return {"source": source, "target": str(target), "state": "conflict", "detail": "broken symlink"}
        try:
            actual.relative_to(repo.resolve())
        except ValueError:
            return {
                "source": source,
                "target": str(target),
                "state": "conflict",
                "detail": "symlink points outside the repo",
            }
        if mode == "symlink" and actual == source_file:
            return {"source": source, "target": str(target), "state": "linked", "detail": "healthy"}
        return {
            "source": source,
            "target": str(target),
            "state": "conflict",
            "detail": "symlink does not point to the expected repo source",
        }

    if not target.exists():
        return {"source": source, "target": str(target), "state": "conflict", "detail": "target is missing"}

    if mode == "symlink":
        return {
            "source": source,
            "target": str(target),
            "state": "conflict",
            "detail": "expected a symlink, found a real file or directory",
        }

    try:
        identical = same_content(source_file, target, mode)
    except (OSError, UnicodeDecodeError, DotSyncError) as exc:
        return {"source": source, "target": str(target), "state": "conflict", "detail": str(exc)}

    if identical:
        state = "templated" if mode == "template" else "copied"
        detail = "rendered output matches" if mode == "template" else "identical"
    else:
        state, detail = "copied", "drifted"
    return {"source": source, "target": str(target), "state": state, "detail": detail}


def is_skipped(path: Path, home: Path) -> bool:
    try:
        rel = path.relative_to(home)
    except ValueError:
        return True
    posix = rel.as_posix()
    if any(posix == skip or posix.startswith(skip + "/") for skip in SKIP_DIRS):
        return True
    return bool(any(part in {"node_modules", ".git", ".dotsync"} for part in rel.parts))


def managed_target_paths(home: Path, manifest: dict[str, dict[str, str]]) -> set[Path]:
    return {expand_target(config["target"], home) for config in manifest.values()}


def find_untracked_candidates(home: Path, managed: set[Path], limit: int = 10000) -> list[Path]:
    """Walk likely dotfile locations, pruning caches and large trees."""
    found: list[Path] = []
    home = home.resolve()

    for root, dirs, files in os.walk(home, followlinks=False):
        root_path = Path(root)
        dirs[:] = [
            name for name in dirs if not is_skipped(root_path / name, home) and not (root_path / name).is_symlink()
        ]
        for name in files:
            path = root_path / name
            if is_skipped(path, home) or path in managed:
                continue
            try:
                if path.is_symlink():
                    continue
                if path.stat().st_size > MAX_FILE_SIZE:
                    continue
            except OSError:
                continue

            rel = path.relative_to(home)
            if name.startswith(".") or rel.parts[:1] == (".config",):
                found.append(path)
                if len(found) >= limit:
                    return found
    return found


def is_binary(data: bytes) -> bool:
    return b"\0" in data


def entropy(text: str) -> float:
    if not text:
        return 0.0
    counts: dict[str, int] = {}
    for char in text:
        counts[char] = counts.get(char, 0) + 1
    length = len(text)
    return -sum((count / length) * math.log2(count / length) for count in counts.values())


def redact_line(line: str) -> str:
    if "-----BEGIN" in line:
        return "***"
    stripped = line.strip()
    if SECRET_NAME_RE.search(line):
        return SECRET_NAME_RE.sub("***", line)
    # Avoid flagging ordinary short words; high-entropy values are often tokens.
    if len(stripped) >= 20 and entropy(stripped) > 4.0:
        return "***"
    return line


def unified_diff(source: Path, target: Path, mode: str, word_diff: bool = False) -> str:
    try:
        left = expected_file_bytes(source, mode)
        right = target.read_bytes()
    except (OSError, DotSyncError) as exc:
        return f"Cannot diff {target}: {exc}\n"

    if len(left) > MAX_FILE_SIZE or len(right) > MAX_FILE_SIZE:
        return f"Skipped large file: {target}\n"
    if is_binary(left) or is_binary(right):
        return f"Skipped binary file: {target}\n"

    old_lines = left.decode("utf-8", errors="replace").splitlines(keepends=True)
    new_lines = right.decode("utf-8", errors="replace").splitlines(keepends=True)
    old_lines = [redact_line(line) for line in old_lines]
    new_lines = [redact_line(line) for line in new_lines]

    if word_diff:
        output = [f"--- repo/{source}\n", f"+++ {target}\n"]
        matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                continue
            before = "".join(old_lines[i1:i2]).rstrip("\n")
            after = "".join(new_lines[j1:j2]).rstrip("\n")
            if tag in {"replace", "delete"} and before:
                output.append("- " + before + "\n")
            if tag in {"replace", "insert"} and after:
                output.append("+ " + after + "\n")
            if before and after and tag == "replace":
                a, b = WORD_RE.findall(before), WORD_RE.findall(after)
                words = difflib.SequenceMatcher(a=a, b=b)
                marked_old: list[str] = []
                marked_new: list[str] = []
                for op, ai, aj, bi, bj in words.get_opcodes():
                    if op == "equal":
                        marked_old.extend(a[ai:aj])
                        marked_new.extend(b[bi:bj])
                    else:
                        marked_old.append("[-" + "".join(a[ai:aj]) + "-]")
                        marked_new.append("{+" + "".join(b[bi:bj]) + "+}")
                output.append("  word: " + "".join(marked_old) + " => " + "".join(marked_new) + "\n")
        return "".join(output)

    return "".join(difflib.unified_diff(old_lines, new_lines, fromfile=f"repo/{source}", tofile=str(target)))


def backup_root(repo: Path) -> Path:
    return repo / ".dotsync" / "backups" / time.strftime("%Y%m%d-%H%M%S")


def backup_path(repo: Path, target: Path) -> Path:
    stamp = backup_root(repo)
    try:
        rel = target.resolve(strict=False).relative_to(Path.home().resolve())
    except ValueError:
        rel = Path(target.anchor.lstrip("/")) / target.relative_to(target.anchor)
    return stamp / rel


def backup_target(repo: Path, target: Path) -> Path | None:
    if not target.exists() and not target.is_symlink():
        return None
    destination = backup_path(repo, target)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        os.symlink(os.readlink(target), destination)
    elif target.is_dir():
        shutil.copytree(target, destination, symlinks=True, copy_function=shutil.copy2)
    else:
        shutil.copy2(target, destination, follow_symlinks=False)
    return destination


def preserve_metadata(target: Path, temp_path: Path) -> None:
    """Best-effort mode and stat preservation for a replaced regular file."""
    try:
        info = target.stat(follow_symlinks=False)
        if stat.S_ISREG(info.st_mode):
            os.chmod(temp_path, stat.S_IMODE(info.st_mode))
            shutil.copystat(target, temp_path, follow_symlinks=False)
            os.chmod(temp_path, stat.S_IMODE(info.st_mode))
    except OSError:
        pass


def atomic_write_file(target: Path, data: bytes) -> None:
    import tempfile

    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.dotsync-", dir=target.parent)
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if target.exists() and not target.is_symlink():
            preserve_metadata(target, temp)
        os.replace(temp, target)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()


def copy_tree_to_stage(source: Path, stage: Path, mode: str) -> None:
    shutil.copytree(source, stage, symlinks=True, copy_function=shutil.copy2)
    if mode == "template":
        for path in list(_scandir_glob(stage, "*.tmpl", recursive=True)):
            rendered = render_template(path)
            destination = path.with_suffix("")
            atomic_write_file(destination, rendered)
            path.unlink()


def write_symlink(target: Path, source: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.parent / f".{target.name}.dotsync-{os.getpid()}"
    with contextlib.suppress(FileNotFoundError):
        temp.unlink()
    os.symlink(source, temp, target_is_directory=source.is_dir())
    os.replace(temp, target)


def apply_one(repo: Path, source: str, config: dict[str, str], home: Path) -> Path | None:
    import tempfile

    src = source_path(repo, source)
    target = expand_target(config["target"], home)
    mode = config["mode"]
    if not src.exists():
        msg = f"Repo source is missing: {src}"
        raise DotSyncError(msg)

    saved = backup_target(repo, target)
    try:
        if mode == "symlink":
            write_symlink(target, src)
        elif src.is_dir():
            target.parent.mkdir(parents=True, exist_ok=True)
            stage = Path(tempfile.mkdtemp(prefix=f".{target.name}.dotsync-", dir=target.parent))
            stage.rmdir()
            try:
                copy_tree_to_stage(src, stage, mode)
                if target.exists() or target.is_symlink():
                    if target.is_dir() and not target.is_symlink():
                        shutil.rmtree(target)
                    else:
                        target.unlink()
                os.replace(stage, target)
            finally:
                if stage.exists():
                    shutil.rmtree(stage, ignore_errors=True)
        else:
            data = expected_file_bytes(src, mode)
            atomic_write_file(target, data)
    except Exception:
        # Backups are retained even if the operation fails, for manual recovery.
        raise
    return saved


def toml_quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def add_manifest_entry(repo: Path, source: str, target: str) -> None:
    manifest = repo / MANIFEST_NAME
    text = manifest.read_text(encoding="utf-8") if manifest.exists() else ""
    entries = load_manifest(repo) if manifest.exists() else {}
    if source in entries:
        msg = f"Manifest already manages {source!r}"
        raise DotSyncError(msg)

    line = f'{toml_quote(source)} = {{ target = {toml_quote(target)}, mode = "copy" }}\n'
    table_match = re.search(r"(?m)^\[dotfiles\]\s*$", text)
    if not table_match:
        text = text.rstrip() + "\n\n[dotfiles]\n" + line
    else:
        start = table_match.end()
        next_table = re.search(r"(?m)^\[", text[start:])
        insert_at = start + next_table.start() if next_table else len(text)
        before, after = text[:insert_at], text[insert_at:]
        if before and not before.endswith("\n"):
            before += "\n"
        text = before + line + after
    atomic_write_file(manifest, text.encode("utf-8"))


def command_scan(args: argparse.Namespace, repo: Path, home: Path, manifest: dict[str, dict[str, str]]) -> int:
    rows = [classify(repo, home, source, config) for source, config in manifest.items()]
    for row in rows:
        print(f"{row['state']:18} {row['target']}  ({row['detail']})")

    if args.untracked:
        managed = managed_target_paths(home, manifest)
        for path in find_untracked_candidates(home, managed):
            print(f"{'untracked-candidate':18} {path}")
    return 0


def command_drift(args: argparse.Namespace, repo: Path, home: Path, manifest: dict[str, dict[str, str]]) -> int:
    drift_count = 0
    for source, config in manifest.items():
        row = classify(repo, home, source, config)
        if row["detail"] != "drifted":
            continue
        drift_count += 1
        src = source_path(repo, source)
        target = expand_target(config["target"], home)
        print(f"\n### {target} ({source})")
        if src.is_file() and target.is_file() and not target.is_symlink():
            print(unified_diff(src, target, config["mode"], args.word_diff), end="")
        else:
            print("Directory drift detected; use scan for status details.")
    if not drift_count:
        print("No copied/template drift detected.")
    return 0


def command_apply(args: argparse.Namespace, repo: Path, home: Path, manifest: dict[str, dict[str, str]]) -> int:
    selected = args.only
    if not selected:
        msg = "apply requires --only PATH; broad apply is intentionally disabled"
        raise DotSyncError(msg)

    requested = expand_target(selected, home)
    matches = [
        (source, config) for source, config in manifest.items() if expand_target(config["target"], home) == requested
    ]
    if not matches:
        msg = f"No manifest entry targets {requested}"
        raise DotSyncError(msg)
    if len(matches) > 1:
        msg = f"More than one manifest entry targets {requested}"
        raise DotSyncError(msg)

    source, config = matches[0]
    saved = apply_one(repo, source, config, home)
    print(f"Applied {requested}")
    print(f"Restore backup: {saved or '(target did not previously exist)'}")
    return 0


def command_adopt(args: argparse.Namespace, repo: Path, home: Path, manifest: dict[str, dict[str, str]]) -> int:
    target = expand_target(args.path, home)
    if not target.exists() or target.is_symlink():
        msg = "adopt currently requires an existing regular file or directory"
        raise DotSyncError(msg)
    if not target.is_file() and not target.is_dir():
        msg = "adopt supports regular files and directories only"
        raise DotSyncError(msg)

    backup = backup_target(repo, target)
    rel_target = target.relative_to(home)
    source_rel = Path("adopted") / rel_target
    destination = repo / source_rel
    if destination.exists():
        msg = f"Repo source already exists: {destination}"
        raise DotSyncError(msg)

    destination.parent.mkdir(parents=True, exist_ok=True)
    if target.is_dir():
        shutil.copytree(target, destination, symlinks=True, copy_function=shutil.copy2)
    else:
        shutil.copy2(target, destination)
    add_manifest_entry(repo, source_rel.as_posix(), "~/" + rel_target.as_posix())

    print(f"Adopted {target} as {source_rel.as_posix()} (copy mode)")
    print(f"Backup: {backup or '(none)'}")
    print("Remember to commit the new source file and .dotsync.toml.")
    return 0


def command_secrets(args: argparse.Namespace, repo: Path, manifest: dict[str, dict[str, str]]) -> int:
    findings = 0
    for source in manifest:
        path = source_path(repo, source)
        candidates: Iterable[Path] = _scandir_glob(path, "*", recursive=True) if path.is_dir() else [path]
        for file in candidates:
            if not file.is_file() or file.is_symlink():
                continue
            try:
                if file.stat().st_size > MAX_FILE_SIZE:
                    continue
                data = file.read_bytes()
                if is_binary(data):
                    continue
                for number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
                    if SECRET_NAME_RE.search(line) or "-----BEGIN" in line:
                        print(f"{file.relative_to(repo)}:{number}: possible secret (value hidden)")
                        findings += 1
                    elif len(line.strip()) >= 20 and entropy(line.strip()) > 4.0:
                        print(f"{file.relative_to(repo)}:{number}: high-entropy value (hidden)")
                        findings += 1
            except OSError:
                continue
    if not findings:
        print("No likely secrets found in managed repo files.")
    return 0


def discover_repo(value: str | None) -> Path:
    if value:
        repo = Path(value).expanduser().resolve()
    else:
        current = Path.cwd().resolve()
        repo = next((p for p in (current, *current.parents) if (p / MANIFEST_NAME).is_file()), current)
    if not (repo / MANIFEST_NAME).is_file():
        msg = f"Cannot find {MANIFEST_NAME}; pass --repo PATH or run inside the repo"
        raise DotSyncError(msg)
    return repo


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dotsync", description="Audit dotfiles for drift, then apply one selected target safely."
    )
    parser.add_argument("-r", "--repo", help="dotfiles repo root (defaults to current/ancestor)")
    parser.add_argument("--home", default=str(Path.home()), help="home directory (default: %(default)s)")
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="classify managed files and optionally find candidates")
    scan.add_argument("-u", "--untracked", action="store_true", help="also report likely unmanaged dotfiles")

    drift = sub.add_parser("drift", help="show diffs for copied/template files that drifted")
    drift.add_argument("-w", "--word-diff", action="store_true", help="add word-level change markers")

    apply = sub.add_parser("apply", help="apply exactly one managed target")
    apply.add_argument("-o", "--only", required=True, metavar="PATH", help="target path to apply")

    adopt = sub.add_parser("adopt", help="copy an existing file into the repo and manage it")
    adopt.add_argument("path", help="existing path under HOME")
    adopt.add_argument(
        "-a", "--as", dest="mode", choices=("copied",), default="copied", help="adoption mode (currently: copied)"
    )

    sub.add_parser("secrets", help="report likely secrets in managed repo files")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        repo = discover_repo(args.repo)
        home = Path(args.home).expanduser().resolve()
        manifest = load_manifest(repo)

        if args.command == "scan":
            return command_scan(args, repo, home, manifest)
        if args.command == "drift":
            return command_drift(args, repo, home, manifest)
        if args.command == "apply":
            return command_apply(args, repo, home, manifest)
        if args.command == "adopt":
            return command_adopt(args, repo, home, manifest)
        if args.command == "secrets":
            return command_secrets(args, repo, manifest)
        parser.error("unknown command")
    except (DotSyncError, OSError) as exc:
        print(f"dotsync: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
