#!/data/data/com.termux/files/usr/bin/env python

"""Convert Bash/sh scripts to Zsh and back (Termux-oriented).

Modes (mutually exclusive, default --check):
    --check      verify the tree (shebangs, Bash-only syntax, symlinks, `-n` syntax)
    --dry-run    show what --apply would do without touching anything
    --apply      perform the migration (atomic writes, rollback on failure)
"""

from __future__ import annotations
import argparse
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
import contextlib
from dataclasses import dataclass, field
import fnmatch
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Final, Literal, TypeAlias, cast


Kind: TypeAlias = Literal["sh", "zsh"]
Direction: TypeAlias = Literal["auto", "sh2zsh", "zsh2sh"]
Subs: TypeAlias = tuple[tuple["re.Pattern[str]", str], ...]

PREFIX: Final[str] = os.environ.get("PREFIX", "/data/data/com.termux/files/usr")
ZSH_SHEBANG: Final[str] = f"#!{PREFIX}/bin/zsh"
SH_SHEBANG: Final[str] = f"#!{PREFIX}/bin/bash"
ZSH_PROLOGUE_LINES: Final[tuple[str, ...]] = ("setopt SH_WORD_SPLIT GLOB_SUBST", "unsetopt NOMATCH")
MAX_FILE_SIZE: Final[int] = 2 * 1024 * 1024
SKIP_DIRS: Final[frozenset[str]] = frozenset({
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".mypy_cache",
    ".ruff_cache",
})
KINDS_BY_DIRECTION: Final[dict[Direction, frozenset[Kind]]] = {
    "sh2zsh": frozenset({"sh"}),
    "zsh2sh": frozenset({"zsh"}),
    "auto": frozenset({"sh", "zsh"}),
}
# `**` is native in zsh

BASH_TO_ZSH: Final[dict[str, str]] = {
    "nullglob": "NULL_GLOB",
    "dotglob": "GLOB_DOTS",
    "nocaseglob": "NO_CASE_GLOB",
    "extglob": "KSH_GLOB",
    "globstar": "",
}
ZSH_TO_BASH: Final[dict[str, str]] = {
    "NULLGLOB": "nullglob",
    "GLOBDOTS": "dotglob",
    "NOCASEGLOB": "nocaseglob",
    "KSHGLOB": "extglob",
}
SHOPT_RE: Final = re.compile(
    r"^(?P<indent>[ \t]*)shopt[ \t]+-(?P<flag>[su])[ \t]+"
    r"(?P<opts>[A-Za-z_]+(?:[ \t]+[A-Za-z_]+)*)[ \t]*(?P<tail>#.*)?$"
)
SETOPT_RE: Final = re.compile(
    r"^(?P<indent>[ \t]*)(?P<cmd>setopt|unsetopt)[ \t]+"
    r"(?P<opts>[A-Za-z_]+(?:[ \t]+[A-Za-z_]+)*)[ \t]*(?P<tail>#.*)?$"
)
SH_TO_ZSH_SUBS: Final[Subs] = (
    (re.compile(r"\bdeclare\s+-A\b"), "typeset -A"),
    (re.compile(r"\bdeclare\s+-a\b"), "typeset -a"),
    (re.compile(r"\bdeclare\s+-i\b"), "typeset -i"),
    (re.compile(r"\btype\s+-P\b"), "whence -p"),
)
ZSH_TO_SH_SUBS: Final[Subs] = (
    (re.compile(r"\btypeset\s+-A\b"), "declare -A"),
    (re.compile(r"\btypeset\s+-a\b"), "declare -a"),
    (re.compile(r"\btypeset\s+-i\b"), "declare -i"),
    (re.compile(r"\bwhence\s+-p\b"), "type -P"),
)
BASH_ONLY_PATTERNS: Final[tuple[re.Pattern[str], ...]] = tuple(
    re.compile(p)
    for p in (
        r"\bshopt\b",
        r"\bmapfile\b",
        r"\breadarray\b",
        r"\bcompgen\b",
        r"\bexport\s+-f\b",
        r"\bdeclare\s+-n\b",
        r"\btype\s+-P\b",
        r"\bread\s+[^\n]*\s-p\s",
        r"\$\{![^}]+\}",
    )
)


class Log:
    """Tiny logger honouring --verbose / --quiet."""

    __slots__ = ("quiet", "verbose")

    def __init__(
        self,
        *,
        verbose: bool,
        quiet: bool,
    ) -> None:
        self.verbose = verbose
        self.quiet = quiet

    def info(
        self,
        message: str,
    ) -> None:
        if not self.quiet:
            print(message)

    def debug(
        self,
        message: str,
    ) -> None:
        if self.verbose and not self.quiet:
            print(message)

    def warn(
        self,
        message: str,
    ) -> None:
        print(f"WARNING: {message}", file=sys.stderr)


@dataclass(frozen=True, slots=True)
class Options:
    paths: tuple[str, ...]
    direction: Direction
    excludes: tuple[str, ...]
    max_size: int
    jobs: int
    refs: bool
    bare_refs: bool
    refs_root: Path | None
    symlinks: bool
    git_mv: bool
    syntax: bool
    log: Log


@dataclass(frozen=True, slots=True)
class Script:
    path: Path
    kind: Kind


@dataclass(slots=True)
class Plan:
    source: Path
    dest: Path
    kind: Kind
    original: bytes
    new: bytes
    mode: int


@dataclass(slots=True)
class MigrationResult:
    scripts: int = 0
    links: int = 0
    references: int = 0
    failures: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class RefMaps:
    named: dict[str, str]
    bare: dict[str, str]


# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #
def resolve_input(
    raw: str,
    base_dir: Path,
) -> Path:
    target = Path(raw).expanduser()
    return target if target.is_absolute() else base_dir / target


def display(
    path: Path,
    base_dir: Path,
) -> str:
    try:
        return str(path.relative_to(base_dir))
    except ValueError:
        return str(path)


def parse_shebang(
    line: str,
) -> tuple[str, list[str]] | None:
    """Return (interpreter basename, extra args) or None if not a shebang."""
    if not line.startswith("#!"):
        return None
    parts = line[2:].split()
    if not parts:
        return None
    name = Path(parts[0]).name
    args = parts[1:]
    if name == "env":
        words = [w for w in args if not w.startswith("-") and "=" not in w]
        if not words:
            return None
        return Path(words[0]).name, []
    return name, args


def kind_from_interpreter(
    name: str,
) -> Kind | None:
    if name.startswith("zsh"):
        return "zsh"
    if name in {"sh", "bash", "dash", "ash"}:
        return "sh"
    return None


def read_first_line(
    path: Path,
) -> str:
    with path.open("rb") as handle:
        head = handle.readline(512)
    return head.decode("utf-8", "replace").rstrip("\r\n")


def detect_script_kind(
    path: Path,
) -> Kind | None:
    suffix = path.suffix.lower()
    if suffix == ".sh":
        return "sh"
    if suffix == ".zsh":
        return "zsh"
    try:
        parsed = parse_shebang(read_first_line(path))
    except OSError:
        return None
    return kind_from_interpreter(parsed[0]) if parsed else None


def is_excluded(
    path: Path,
    patterns: Sequence[str],
) -> bool:
    return any(fnmatch.fnmatch(path.name, pattern) or fnmatch.fnmatch(str(path), pattern) for pattern in patterns)


def iter_entries(
    root: Path,
    excludes: Sequence[str],
) -> Iterator[Path]:
    """Walk `root` once, pruning noise dirs; symlinked dirs are yielded as entries."""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not is_excluded(base / d, excludes))
        names = filenames + [d for d in dirnames if (base / d).is_symlink()]
        for name in sorted(names):
            path = base / name
            if not is_excluded(path, excludes):
                yield path


def discover(
    opts: Options,
    base_dir: Path,
) -> tuple[list[Script], list[Path]]:
    scripts: list[Script] = []
    links: list[Path] = []
    seen_scripts: set[Path] = set()
    seen_links: set[Path] = set()
    for raw in opts.paths:
        target = resolve_input(raw, base_dir)
        candidates: Iterator[Path]
        if target.is_symlink() or target.is_file():
            candidates = iter((target,))
        elif target.is_dir():
            candidates = iter_entries(target, opts.excludes)
        else:
            raise FileNotFoundError(f"path not found: {raw}")
        for item in candidates:
            if item.is_symlink():
                if item not in seen_links:
                    seen_links.add(item)
                    links.append(item)
                continue
            try:
                info = item.stat()
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_size > opts.max_size:
                continue
            kind = detect_script_kind(item)
            if kind is None:
                continue
            key = item.resolve()
            if key not in seen_scripts:
                seen_scripts.add(key)
                scripts.append(Script(item, kind))
    return scripts, links


# --------------------------------------------------------------------------- #
# Text rewriting
# --------------------------------------------------------------------------- #
def split_eol(
    line: str,
) -> tuple[str, str]:
    body = line.rstrip("\r\n")
    return body, line[len(body) :]


def detect_newline(
    lines: Sequence[str],
) -> str:
    return "\r\n" if lines and lines[0].endswith("\r\n") else "\n"


def replace_shebang(
    lines: list[str],
    shebang: str,
) -> list[str]:
    newline = detect_newline(lines)
    if lines and lines[0].startswith("#!"):
        body, eol = split_eol(lines[0])
        parsed = parse_shebang(body)
        args = parsed[1] if parsed else []
        lines[0] = " ".join([shebang, *args]) + (eol or newline)
    else:
        lines.insert(0, shebang + newline)
    return lines


def has_prologue(
    lines: Sequence[str],
) -> bool:
    return tuple(split_eol(line)[0] for line in lines[1:3]) == ZSH_PROLOGUE_LINES


def _with_tail(
    out: list[str],
    tail: str,
) -> list[str]:
    if tail and out:
        out[-1] = f"{out[-1]}  {tail}"
    return out


def shopt_to_setopt(
    body: str,
) -> list[str]:
    match = SHOPT_RE.match(body)
    if match is None:
        return [body]
    indent: str = match["indent"]
    flag: str = match["flag"]
    options: list[str] = match["opts"].split()
    zsh_opts = [BASH_TO_ZSH[o] for o in options if BASH_TO_ZSH.get(o)]
    leftover = [o for o in options if o not in BASH_TO_ZSH]
    command = "setopt" if flag == "s" else "unsetopt"
    out: list[str] = []
    if zsh_opts:
        out.append(f"{indent}{command} {' '.join(zsh_opts)}")
    if leftover:
        out.append(f"{indent}shopt -{flag} {' '.join(leftover)}")
    if not out:
        out.append(f"{indent}# shopt -{flag} {' '.join(options)} (built in to zsh)")
    return _with_tail(out, match["tail"] or "")


def setopt_to_shopt(
    body: str,
) -> list[str]:
    match = SETOPT_RE.match(body)
    if match is None:
        return [body]
    indent: str = match["indent"]
    command: str = match["cmd"]
    mapped: list[str] = []
    leftover: list[str] = []
    for option in match["opts"].split():
        key = option.replace("_", "").upper()
        if key in ZSH_TO_BASH:
            mapped.append(ZSH_TO_BASH[key])
        else:
            leftover.append(option)
    if not mapped:
        return [body]
    flag = "s" if command == "setopt" else "u"
    out = [f"{indent}shopt -{flag} {' '.join(mapped)}"]
    if leftover:
        out.append(f"{indent}{command} {' '.join(leftover)}")
    return _with_tail(out, match["tail"] or "")


def transform_lines(
    text: str,
    convert: Callable[[str], list[str]],
    subs: Subs,
) -> list[str]:
    result: list[str] = []
    for line in text.splitlines(keepends=True):
        body, eol = split_eol(line)
        new_bodies = convert(body)
        last = len(new_bodies) - 1
        for index, new_body in enumerate(new_bodies):
            for pattern, replacement in subs:
                new_body = pattern.sub(replacement, new_body)
            result.append(new_body + (eol if index == last else (eol or "\n")))
    return result


def rewrite_sh_to_zsh(
    text: str,
) -> str:
    lines = transform_lines(text, shopt_to_setopt, SH_TO_ZSH_SUBS)
    lines = replace_shebang(lines, ZSH_SHEBANG)
    if not has_prologue(lines):
        newline = detect_newline(lines)
        lines[1:1] = [prologue + newline for prologue in ZSH_PROLOGUE_LINES]
    return "".join(lines)


def rewrite_zsh_to_sh(
    text: str,
) -> str:
    lines = transform_lines(text, setopt_to_shopt, ZSH_TO_SH_SUBS)
    lines = replace_shebang(lines, SH_SHEBANG)
    if has_prologue(lines):
        del lines[1:3]
    return "".join(lines)


# --------------------------------------------------------------------------- #
# Filesystem / git helpers
# --------------------------------------------------------------------------- #
def atomic_write(
    dest: Path,
    data: bytes,
    mode: int | None = None,
) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        if mode is not None:
            with contextlib.suppress(OSError):
                tmp.chmod(stat.S_IMODE(mode))
        os.replace(tmp, dest)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def find_git_root(
    start: Path,
) -> Path | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], cwd=start, text=True, capture_output=True, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    output = result.stdout.strip()
    return Path(output) if result.returncode == 0 and output else None


def git_move(
    root: Path,
    source: Path,
    dest: Path,
) -> bool:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "mv", "--", str(source), str(dest)], capture_output=True, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def list_repo_files(
    root: Path,
    use_git: bool,
    excludes: Sequence[str],
) -> list[Path]:
    if not use_git:
        return list(iter_entries(root, excludes))
    try:
        listed = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            capture_output=True,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(f"could not enumerate repository files: {error}") from error
    return [root / os.fsdecode(raw) for raw in listed.split(b"\0") if raw]


# --------------------------------------------------------------------------- #
# Migration
# --------------------------------------------------------------------------- #
def migration_target(
    source: Path,
    kind: Kind,
) -> Path:
    return source.with_suffix(".zsh" if kind == "sh" else ".sh")


def build_plans(
    scripts: Sequence[Script],
    kinds: frozenset[Kind],
    log: Log,
) -> list[Plan]:
    plans: list[Plan] = []
    for script in scripts:
        if script.kind not in kinds:
            continue
        try:
            original = script.path.read_bytes()
            text = original.decode("utf-8")
            mode = script.path.stat().st_mode
        except (OSError, UnicodeDecodeError) as error:
            log.warn(f"skipping {script.path}: {error}")
            continue
        converted = rewrite_sh_to_zsh(text) if script.kind == "sh" else rewrite_zsh_to_sh(text)
        plans.append(
            Plan(
                source=script.path,
                dest=migration_target(script.path, script.kind),
                kind=script.kind,
                original=original,
                new=converted.encode("utf-8"),
                mode=mode,
            )
        )
    return plans


def ensure_no_conflicts(
    plans: Sequence[Plan],
) -> None:
    counts: dict[Path, int] = {}
    for plan in plans:
        counts[plan.dest] = counts.get(plan.dest, 0) + 1
    conflicts = [str(d) for d, n in counts.items() if n > 1 or os.path.lexists(d)]
    if conflicts:
        raise RuntimeError("refusing to overwrite existing destinations: " + ", ".join(conflicts))


def plan_symlink_changes(
    links: Sequence[Path],
    moved: dict[str, Plan],
    log: Log,
) -> list[tuple[Path, str, str]]:
    changes: list[tuple[Path, str, str]] = []
    for link in links:
        try:
            raw = os.readlink(link)
        except OSError as error:
            log.warn(f"could not read symlink {link}: {error}")
            continue
        absolute = raw if os.path.isabs(raw) else os.path.join(link.parent, raw)
        plan = moved.get(os.path.abspath(absolute))
        if plan is None:
            continue
        old_suffix = plan.source.suffix
        stem = raw[: -len(old_suffix)] if old_suffix and raw.endswith(old_suffix) else raw
        changes.append((link, raw, stem + plan.dest.suffix))
    return changes


def retarget_symlink(
    link: Path,
    new_target: str,
) -> None:
    tmp = link.with_name(f".{link.name}.shconv-tmp")
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(new_target)
    try:
        os.replace(tmp, link)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


def _add_ref(
    mapping: dict[str, str],
    conflicts: set[str],
    old: str,
    new: str,
) -> None:
    if old in conflicts:
        return
    if mapping.get(old, new) != new:
        conflicts.add(old)
        mapping.pop(old, None)
    else:
        mapping[old] = new


def build_ref_maps(
    plans: Sequence[Plan],
    bare: bool,
) -> RefMaps:
    named: dict[str, str] = {}
    bare_map: dict[str, str] = {}
    named_conflicts: set[str] = set()
    bare_conflicts: set[str] = set()
    for plan in plans:
        _add_ref(named, named_conflicts, plan.source.name, plan.dest.name)
        if bare and plan.source.suffix == "":
            _add_ref(bare_map, bare_conflicts, plan.source.name, plan.dest.name)
    return RefMaps(named, bare_map)


def drop_ambiguous(
    maps: RefMaps,
    repo_files: Iterable[Path],
    plans: Sequence[Plan],
    log: Log,
) -> RefMaps:
    """Skip names that also belong to unrelated files, since refs are basename-based."""
    wanted = set(maps.named) | set(maps.bare)
    source_real = {os.path.realpath(p.source) for p in plans}
    ambiguous = {f.name for f in repo_files if f.name in wanted and os.path.realpath(f) not in source_real}
    for name in sorted(ambiguous):
        log.warn(f"not rewriting references to '{name}': another file shares that name")
    return RefMaps(
        {k: v for k, v in maps.named.items() if k not in ambiguous},
        {k: v for k, v in maps.bare.items() if k not in ambiguous},
    )


def build_patterns(
    maps: RefMaps,
) -> list[tuple[re.Pattern[str], dict[str, str]]]:
    patterns: list[tuple[re.Pattern[str], dict[str, str]]] = []
    for mapping, lookbehind in ((maps.named, r"(?<![\w.-])"), (maps.bare, r"(?<=/)")):
        if not mapping:
            continue
        alternatives = "|".join(re.escape(n) for n in sorted(mapping, key=len, reverse=True))
        patterns.append((re.compile(rf"{lookbehind}(?:{alternatives})(?![\w-]|\.\w)"), mapping))
    return patterns


def _replacer(
    mapping: dict[str, str],
) -> Callable[[re.Match[str]], str]:

    def replace(
        match: re.Match[str],
    ) -> str:
        return mapping[match.group(0)]

    return replace


def apply_patterns(
    text: str,
    patterns: Sequence[tuple[re.Pattern[str], dict[str, str]]],
) -> str:
    for pattern, mapping in patterns:
        text = pattern.sub(_replacer(mapping), text)
    return text


def rewrite_references(
    files: Iterable[Path],
    patterns: Sequence[tuple[re.Pattern[str], dict[str, str]]],
    opts: Options,
    *,
    dry_run: bool,
) -> int:
    if not patterns:
        return 0
    self_path = Path(__file__).resolve()
    changed = 0
    for path in files:
        if path.is_symlink() or is_excluded(path, opts.excludes):
            continue
        try:
            info = path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > opts.max_size:
                continue
            if path.name == self_path.name and path.resolve() == self_path:
                continue
            original = path.read_bytes()
        except OSError:
            continue
        if b"\0" in original:
            continue
        try:
            text = original.decode("utf-8")
        except UnicodeDecodeError:
            continue
        updated = apply_patterns(text, patterns)
        if updated == text:
            continue
        changed += 1
        opts.log.debug(f"  refs: {path}")
        if not dry_run:
            try:
                atomic_write(path, updated.encode("utf-8"), info.st_mode)
            except OSError as error:
                raise RuntimeError(f"could not update {path}: {error}") from error
    return changed


def rollback(
    done: Sequence[tuple[Plan, bool]],
    git_root: Path | None,
    log: Log,
) -> None:
    for plan, git_moved in reversed(done):
        try:
            if git_moved and git_root is not None:
                git_move(git_root, plan.dest, plan.source)
            atomic_write(plan.source, plan.original, plan.mode)
            if plan.dest != plan.source:
                plan.dest.unlink(missing_ok=True)
        except OSError as error:
            log.warn(f"rollback failed for {plan.source}: {error}")


def migrate(
    opts: Options,
    scripts: Sequence[Script],
    links: Sequence[Path],
    base_dir: Path,
    *,
    dry_run: bool,
) -> MigrationResult:
    log = opts.log
    plans = build_plans(scripts, KINDS_BY_DIRECTION[opts.direction], log)
    result = MigrationResult(scripts=len(plans))
    if not plans:
        return result
    ensure_no_conflicts(plans)

    git_root = find_git_root(base_dir) if (opts.refs or opts.git_mv) else None
    ref_root = opts.refs_root or git_root
    use_git = opts.refs_root is None
    moved = {os.path.abspath(p.source): p for p in plans}
    link_changes = plan_symlink_changes(links, moved, log) if opts.symlinks else []

    patterns: list[tuple[re.Pattern[str], dict[str, str]]] = []
    listing_before: list[Path] = []
    if opts.refs:
        if ref_root is None:
            log.info("not inside a git repository; skipping reference rewrite (see --refs-root)")
        else:
            listing_before = list_repo_files(ref_root, use_git, opts.excludes)
            maps = build_ref_maps(plans, opts.bare_refs)
            patterns = build_patterns(drop_ambiguous(maps, listing_before, plans, log))

    if dry_run:
        for plan in plans:
            log.info(f"  {display(plan.source, base_dir)} -> {plan.dest.name}")
        for link, old, new in link_changes:
            log.info(f"  link {display(link, base_dir)}: {old} -> {new}")
        result.links = len(link_changes)
        result.references = rewrite_references(listing_before, patterns, opts, dry_run=True)
        return result

    done: list[tuple[Plan, bool]] = []
    for plan in plans:
        git_moved = False
        try:
            if opts.git_mv and git_root is not None:
                git_moved = git_move(git_root, plan.source, plan.dest)
            atomic_write(plan.dest, plan.new, plan.mode)
            if not git_moved:
                plan.source.unlink()
        except OSError as error:
            done.append((plan, git_moved))
            rollback(done, git_root, log)
            raise RuntimeError(f"could not convert {plan.source} to {plan.dest}: {error}") from error
        done.append((plan, git_moved))
        log.debug(f"  {display(plan.source, base_dir)} -> {plan.dest.name}")

    for link, _old, new_target in link_changes:
        try:
            retarget_symlink(link, new_target)
            result.links += 1
        except OSError as error:
            result.failures.append(f"could not retarget symlink {link}: {error}")

    if patterns and ref_root is not None:
        listing_after = list_repo_files(ref_root, use_git, opts.excludes)
        result.references = rewrite_references(listing_after, patterns, opts, dry_run=False)
    return result


# --------------------------------------------------------------------------- #
# Check
# --------------------------------------------------------------------------- #
def find_bash_only_syntax(
    path: Path,
    text: str,
) -> list[str]:
    problems: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("#"):
            continue
        for pattern in BASH_ONLY_PATTERNS:
            if pattern.search(line):
                problems.append(f"{path}:{lineno}: unconverted Bash syntax ({pattern.pattern})")
                break
    return problems


def run_syntax_check(
    task: tuple[str, Path, str],
) -> list[str]:
    interpreter, path, shell_name = task
    try:
        result = subprocess.run([interpreter, "-n", str(path)], text=True, capture_output=True, check=False)
    except OSError as error:
        return [f"{path}: could not run {shell_name} syntax check: {error}"]
    if result.returncode == 0:
        return []
    details = result.stderr.strip() or result.stdout.strip() or "unknown error"
    return [f"{path}: {shell_name} syntax check failed: {details}"]


def validate_syntax(
    scripts: Sequence[Script],
    jobs: int,
    log: Log,
) -> list[str]:
    zsh = shutil.which("zsh")
    bash = shutil.which("bash")
    tasks: list[tuple[str, Path, str]] = []
    for script in scripts:
        if script.kind == "zsh" and zsh:
            tasks.append((zsh, script.path, "Zsh"))
        elif script.kind == "sh" and bash:
            tasks.append((bash, script.path, "Bash"))
    if not zsh:
        log.debug("zsh not found; skipping Zsh syntax checks")
    if not tasks:
        return []
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        return [problem for batch in pool.map(run_syntax_check, tasks) for problem in batch]


def check(
    opts: Options,
    scripts: Sequence[Script],
    links: Sequence[Path],
) -> tuple[list[str], int]:
    problems: list[str] = []
    direction = opts.direction
    if direction == "sh2zsh":
        leftover = [s for s in scripts if s.kind == "sh"]
    elif direction == "zsh2sh":
        leftover = [s for s in scripts if s.kind == "zsh"]
    else:
        leftover = []
    if leftover:
        names = ", ".join(str(s.path) for s in leftover)
        problems.append(f"{len(leftover)} unconverted script(s) remain: {names}")

    verified = [s for s in scripts if s.kind in KINDS_BY_DIRECTION[direction] and s not in leftover]
    # sh2zsh verifies zsh results; zsh2sh verifies sh results; auto verifies everything.
    if direction == "sh2zsh":
        verified = [s for s in scripts if s.kind == "zsh"]
    elif direction == "zsh2sh":
        verified = [s for s in scripts if s.kind == "sh"]
    else:
        verified = list(scripts)

    for script in verified:
        opts.log.debug(f"  checking {script.path}")
        try:
            text = script.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            problems.append(f"cannot read {script.path}: {error}")
            continue
        expected = ZSH_SHEBANG if script.kind == "zsh" else SH_SHEBANG
        first = text.splitlines()[0] if text else ""
        if not first.startswith("#!"):
            problems.append(f"{script.path}: missing shebang")
        elif first.split()[0] != expected:
            problems.append(f"{script.path}: incorrect shebang; expected {expected}")
        if script.kind == "zsh":
            problems.extend(find_bash_only_syntax(script.path, text))

    for link in links:
        try:
            raw = os.readlink(link)
        except OSError:
            continue
        points_at_script = raw.endswith((".sh", ".zsh"))
        if points_at_script and not link.exists():
            problems.append(f"broken symlink: {link} -> {raw}")
        elif (direction == "sh2zsh" and raw.endswith(".sh")) or (direction == "zsh2sh" and raw.endswith(".zsh")):
            problems.append(f"symlink still targets the old extension: {link} -> {raw}")

    if opts.syntax:
        problems.extend(validate_syntax(verified, opts.jobs, opts.log))
    return problems, len(verified)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Convert .sh files to .zsh and vice versa in Termux. "
            "Extensionless scripts with Bash/sh or Zsh shebangs are supported."
        ),
        epilog="Examples:\n  shconv -d sh2zsh --dry-run ~/bin\n  shconv -d sh2zsh --apply --git-mv .\n  shconv -d sh2zsh --check .",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("paths", nargs="*", default=["."], help="Files or directories (default: .).")
    parser.add_argument(
        "-d",
        "--direction",
        choices=("auto", "sh2zsh", "zsh2sh"),
        default="auto",
        help="Conversion direction; auto swaps Bash/sh and Zsh scripts.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("-w", "--write", dest="mode", action="store_const", const="apply", help="Perform the migration.")
    mode.add_argument(
        "-c", "--check", dest="mode", action="store_const", const="check", help="Verify the tree (default)."
    )
    mode.add_argument(
        "-n", "--dry-run", dest="mode", action="store_const", const="dry-run", help="Show what --apply would do."
    )
    parser.set_defaults(mode="check")
    parser.add_argument(
        "-x", "--exclude", action="append", metavar="GLOB", help="Skip matching names/paths (repeatable)."
    )
    parser.add_argument("-g", "--git-mv", action="store_true", help="Use `git mv` for tracked files to keep history.")
    parser.add_argument("-N", "--no-refs", action="store_true", help="Do not rewrite references to renamed scripts.")
    parser.add_argument("-r", "--refs-root", metavar="DIR", help="Rewrite references under DIR (for non-git trees).")
    parser.add_argument(
        "-b",
        "--bare-refs",
        action="store_true",
        help="Also rewrite references to extensionless scripts (only after a '/').",
    )
    parser.add_argument("-o", "--no-symlinks", action="store_true", help="Do not retarget symlinks.")
    parser.add_argument("-O", "--no-syntax-check", action="store_true", help="Skip `zsh -n` / `bash -n` in --check.")
    parser.add_argument("-m", "--max-size", type=int, default=MAX_FILE_SIZE, metavar="BYTES", help="Skip larger files.")
    parser.add_argument("-j", "--jobs", type=int, default=min(4, os.cpu_count() or 1), help="Parallel syntax checks.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Show per-file details.")
    parser.add_argument("-q", "--quiet", action="store_true", help="Only print errors.")
    return parser


def build_options(
    args: argparse.Namespace,
) -> Options:
    refs_root = Path(str(args.refs_root)).expanduser().resolve() if args.refs_root else None
    return Options(
        paths=tuple(cast("list[str]", args.paths)),
        direction=cast(Direction, args.direction),
        excludes=tuple(cast("list[str]", args.exclude or [])),
        max_size=int(args.max_size),
        jobs=int(args.jobs),
        refs=not bool(args.no_refs),
        bare_refs=bool(args.bare_refs),
        refs_root=refs_root,
        symlinks=not bool(args.no_symlinks),
        git_mv=bool(args.git_mv),
        syntax=not bool(args.no_syntax_check),
        log=Log(verbose=bool(args.verbose), quiet=bool(args.quiet)),
    )


def main(
    argv: Sequence[str] | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    opts = build_options(args)
    mode = str(args.mode)
    base_dir = Path.cwd()
    try:
        scripts, links = discover(opts, base_dir)
        if mode == "check":
            problems, verified = check(opts, scripts, links)
            if problems:
                for problem in problems:
                    print(f"ERROR: {problem}", file=sys.stderr)
                return 1
            opts.log.info(f"OK: verified {verified} script(s) and {len(links)} symlink(s).")
            return 0
        dry_run = mode == "dry-run"
        result = migrate(opts, scripts, links, base_dir, dry_run=dry_run)
        verb = "Would migrate" if dry_run else "Migrated"
        verbs = "update" if dry_run else "updated"
        rewrite = "rewrite" if dry_run else "rewrote"
        opts.log.info(
            f"{verb} {result.scripts} script(s), {verbs} {result.links} symlink(s), "
            f"and {rewrite} references in {result.references} file(s)."
        )
        for failure in result.failures:
            print(f"ERROR: {failure}", file=sys.stderr)
        return 1 if result.failures else 0
    except (OSError, RuntimeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
