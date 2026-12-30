#!/data/data/com.termux/files/usr/bin/env python

"""
Static reconciliation of dotenv files, Python environment usage, and
CI config.

"""

from __future__ import annotations
import argparse
import ast
from dataclasses import asdict, dataclass, field
import difflib
from fnmatch import translate
import json
import math
import os
from pathlib import Path
import re
import shlex
import sys
from typing import TYPE_CHECKING, Any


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


DEFAULT_IGNORES: set[str] = {
    "CI",
    "PATH",
    "HOME",
    "PWD",
    "SHELL",
    "VIRTUAL_ENV",
    "LANG",
    "TERM",
    "TMPDIR",
    "PYTHONPATH",
}
SECRET_PREFIXES: tuple[str, str, str, str] = ("sk_live_", "ghp_", "AKIA", "-----BEGIN")
ENV_FILE_NAMES: set[str] = {".env", ".env.local", ".env.production", ".env.staging"}
EXCLUDED_DIRS: set[str] = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    "site-packages",
    "build",
    "dist",
    "vendor",
}
KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
ENV_REF_RE = re.compile(r"\$\{\{\s*(?:vars|secrets|env)\.([A-Za-z_][A-Za-z0-9_]*)")
SHELL_REF_RE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")


@dataclass
class Use:
    key: str
    kind: str  # required, optional, or write
    path: str
    line: int
    default: str | None = None


@dataclass
class Finding:
    code: str
    key: str
    message: str
    severity: str
    path: str | None = None
    line: int | None = None
    value: str | None = field(default=None, repr=False)


@dataclass
class ScanResult:
    uses: list[Use] = field(default_factory=list)
    dynamic: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def parse_dotenv(path: Path) -> dict[str, str]:
    """Parse common dotenv syntax, including export, quoted values and multiline quotes."""
    if not path.is_file():
        return {}

    text = path.read_text(encoding="utf-8-sig", errors="replace")
    # splitlines() handles LF, CRLF, and CR.
    lines = text.splitlines()
    result: dict[str, str] = {}
    i = 0

    while i < len(lines):
        line = lines[i]
        i += 1
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export ") :].lstrip()

        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", stripped)
        if not match:
            continue

        key, raw = match.groups()
        raw = raw.strip()
        if raw.startswith(("'", '"')):
            quote = raw[0]
            value = raw[1:]
            while True:
                end = _closing_quote(value, quote)
                if end >= 0:
                    value = value[:end]
                    break
                if i >= len(lines):
                    break
                value += "\n" + lines[i]
                i += 1
            if quote == '"':
                value = re.sub(r"\\([\\\"$`])", r"\1", value)
        else:
            value = re.split(r"\s+#", raw, maxsplit=1)[0].strip()

        # Preserve interpolation literally; this tool audits names, not runtime values.
        result[key] = value

    return result


def _closing_quote(value: str, quote: str) -> int:
    escaped = False
    for index, char in enumerate(value):
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == quote:
            return index
    return -1


class UsageVisitor(ast.NodeVisitor):
    """Extract environment reads/writes without matching comments or string literals."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.uses: list[Use] = []
        self.dynamic: list[dict[str, Any]] = []
        self.module_names = {"os"}
        self.env_names: set[str] = set()
        self.getenv_names = {"getenv"}
        self.settings_class_depth = 0

    def _record(self, key: str | None, kind: str, node: ast.AST, default: str | None = None) -> None:
        if key is None:
            self.dynamic.append({"path": self.path, "line": getattr(node, "lineno", 0)})
            return
        self.uses.append(Use(key=key, kind=kind, path=self.path, line=getattr(node, "lineno", 0), default=default))

    @staticmethod
    def _string(node: ast.AST | None) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        return None

    def _is_environ(self, node: ast.AST) -> bool:
        return (isinstance(node, ast.Name) and node.id in self.env_names) or (
            isinstance(node, ast.Attribute)
            and node.attr == "environ"
            and isinstance(node.value, ast.Name)
            and node.value.id in self.module_names
        )

    def _is_getenv(self, node: ast.AST) -> bool:
        return (isinstance(node, ast.Name) and node.id in self.getenv_names) or (
            isinstance(node, ast.Attribute)
            and node.attr == "getenv"
            and isinstance(node.value, ast.Name)
            and node.value.id in self.module_names
        )

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name == "os":
                self.module_names.add(alias.asname or "os")

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module == "os":
            for alias in node.names:
                if alias.name == "environ":
                    self.env_names.add(alias.asname or alias.name)
                elif alias.name == "getenv":
                    self.getenv_names.add(alias.asname or alias.name)

    def visit_Assign(self, node: ast.Assign) -> None:
        if self._is_environ(node.value):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self.env_names.add(target.id)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None and self._is_environ(node.value) and isinstance(node.target, ast.Name):
            self.env_names.add(node.target.id)
        self.generic_visit(node)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        if self._is_environ(node.value):
            kind = "write" if isinstance(node.ctx, (ast.Store, ast.Del)) else "required"
            self._record(self._string(node.slice), kind, node)
            # Do not recurse into the key expression; it may itself contain names.
            self.visit(node.value)
            return
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if self._is_environ(node.func):
            # os.environ(...) is not a normal access; still inspect nested calls.
            self.generic_visit(node)
            return

        if isinstance(node.func, ast.Attribute) and self._is_environ(node.func.value):
            method = node.func.attr
            if method in {"get", "setdefault", "pop"} and node.args:
                key = self._string(node.args[0])
                if method == "get":
                    default_node = node.args[1] if len(node.args) > 1 else None
                    if default_node is None:
                        default_node = next((kw.value for kw in node.keywords if kw.arg == "default"), None)
                    default = ast.unparse(default_node) if default_node is not None else None
                    self._record(key, "optional", node, default)
                else:
                    self._record(key, "write", node)
                self.generic_visit(node)
                return

        if self._is_getenv(node.func):
            if node.args:
                key = self._string(node.args[0])
                default_node = node.args[1] if len(node.args) > 1 else None
                if default_node is None:
                    default_node = next((kw.value for kw in node.keywords if kw.arg == "default"), None)
                default = ast.unparse(default_node) if default_node is not None else None
                self._record(key, "optional" if default_node is not None else "required", node, default)
            self.generic_visit(node)
            return

        # Pydantic Field(env="NAME"), django-environ / python-decouple config("NAME").
        if isinstance(node.func, ast.Name) and node.func.id in {"Field", "field"}:
            for kw in node.keywords:
                if kw.arg == "env":
                    value = self._string(kw.value)
                    if value is not None:
                        self._record(value, "optional", node)
        if isinstance(node.func, ast.Name) and node.func.id in {"config", "env"} and node.args:
            key = self._string(node.args[0])
            if key is not None:
                self._record(key, "optional", node)

        self.generic_visit(node)


def scan_python(source: Path) -> ScanResult:
    result = ScanResult()
    if source.is_file():
        files = [source] if source.suffix == ".py" else []
    else:
        files = [
            p
            for p in _scandir_glob(source, "*.py", recursive=True)
            if not any(part in EXCLUDED_DIRS for part in p.parts)
        ]

    for path in sorted(files):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(text, filename=str(path), feature_version=(3, 11))
        except (OSError, SyntaxError, ValueError) as exc:
            result.warnings.append(f"{path}: could not parse Python file: {exc}")
            continue

        visitor = UsageVisitor(str(path))
        visitor.visit(tree)
        result.uses.extend(visitor.uses)
        result.dynamic.extend(visitor.dynamic)

    return result


def scan_ci(root: Path) -> dict[str, set[str]]:
    """Extract likely environment names from common CI/deployment files."""
    inventories: dict[str, set[str]] = {}
    candidates: set[Path] = set()

    for pattern in (
        ".github/workflows/*.yml",
        ".github/workflows/*.yaml",
        "docker-compose*.yml",
        "docker-compose*.yaml",
        "compose*.yml",
        "compose*.yaml",
        "k8s/**/*.yml",
        "k8s/**/*.yaml",
        "kubernetes/**/*.yml",
        "kubernetes/**/*.yaml",
        "Dockerfile",
        "Dockerfile.*",
        "fly.toml",
    ):
        candidates.update(_scandir_glob(root, pattern))

    for path in sorted(p for p in candidates if p.is_file()):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        keys: set[str] = set()
        if path.name.startswith("Dockerfile"):
            for line in text.splitlines():
                line = line.strip()
                match = re.match(r"^(?:ENV|ARG)\s+(.+)$", line, re.IGNORECASE)
                if not match:
                    continue
                try:
                    parts = shlex.split(match.group(1))
                except ValueError:
                    parts = match.group(1).split()
                if parts:
                    first = parts[0]
                    key = first.split("=", 1)[0]
                    if KEY_RE.fullmatch(key):
                        keys.add(key)
        else:
            in_env_section = False
            section_indent = 0
            for line in text.splitlines():
                clean = line.split("#", 1)[0].rstrip()
                if not clean.strip():
                    continue
                indent = len(clean) - len(clean.lstrip())
                stripped = clean.strip()

                # YAML env blocks, including common compose / workflow / k8s forms.
                if re.match(r"^(?:environment|env|envs|secrets)\s*:\s*$", stripped):
                    in_env_section = True
                    section_indent = indent
                    continue
                if in_env_section and indent <= section_indent:
                    in_env_section = False
                if in_env_section:
                    match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:", stripped)
                    if match:
                        keys.add(match.group(1))
                    elif "=" in stripped:
                        candidate = stripped.lstrip("- ").split("=", 1)[0].strip()
                        if KEY_RE.fullmatch(candidate):
                            keys.add(candidate)

                for match in ENV_REF_RE.finditer(clean):
                    keys.add(match.group(1))
                # Shell references matter in workflows and deployment manifests.
                for match in SHELL_REF_RE.finditer(clean):
                    key = match.group(1) or match.group(2)
                    if key and key not in {"{", "}"}:
                        keys.add(key)

                # fly.toml [env] key = "value"
                if path.name == "fly.toml":
                    match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=", stripped)
                    if match:
                        keys.add(match.group(1))

        if keys:
            inventories[str(path.relative_to(root))] = keys

    return inventories


def _git_tracked(root: Path, path: Path) -> bool:
    import subprocess

    try:
        relative = path.resolve().relative_to(root.resolve())
        result = subprocess.run(
            ["git", "ls-files", "--error-unmatch", "--", str(relative)],
            cwd=root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return result.returncode == 0
    except (OSError, ValueError):
        return False


def _entropy(value: str) -> float:
    if not value:
        return 0.0
    counts = {char: value.count(char) for char in set(value)}
    return -sum((n / len(value)) * math.log2(n / len(value)) for n in counts.values())


def _looks_secret(value: str) -> bool:
    candidate = value.strip()
    if any(candidate.startswith(prefix) for prefix in SECRET_PREFIXES):
        return True
    # Narrow heuristic: long values with sufficient character variety and entropy.
    return len(candidate) >= 20 and len(set(candidate)) >= 10 and _entropy(candidate) >= 3.5


def _canonical_key(key: str) -> str:
    pieces = key.upper().split("_")
    replacements = {"DB": "DATABASE", "PWD": "PASSWORD", "ADDR": "ADDRESS"}
    return "_".join(replacements.get(piece, piece) for piece in pieces)


def _severity(code: str, configured: dict[str, str]) -> str:
    defaults = {
        "E001": "error",
        "E002": "warning",
        "E003": "error",
        "E004": "info",
        "E005": "warning",
        "E006": "error",
        "E007": "warning",
        "E008": "info",
    }
    return configured.get(code, defaults[code])


def reconcile(
    root: Path,
    example_path: Path,
    active_env_path: Path | None,
    source_path: Path,
    required: set[str],
    ignores: set[str],
    severity_overrides: dict[str, str],
) -> tuple[list[Finding], ScanResult, dict[str, str], dict[str, str], dict[str, set[str]]]:
    scan = scan_python(source_path)
    example = parse_dotenv(example_path)
    active = parse_dotenv(active_env_path) if active_env_path else {}
    ci_files = scan_ci(root)

    reads = {use.key for use in scan.uses if use.kind in {"required", "optional"}}
    required_reads = {use.key for use in scan.uses if use.kind == "required"}
    ci_keys = set().union(*ci_files.values()) if ci_files else set()
    ignored = set(ignores) | DEFAULT_IGNORES
    reads = {key for key in reads if key not in ignored and not key.startswith("PYTEST_")}
    required_reads = {key for key in required_reads if key not in ignored and not key.startswith("PYTEST_")}
    example_keys = set(example) - ignored
    active_keys = set(active) - ignored
    ci_keys = {key for key in ci_keys if key not in ignored and not key.startswith("PYTEST_")}

    findings: list[Finding] = []

    def add(
        code: str, key: str, message: str, path: str | None = None, line: int | None = None, value: str | None = None
    ) -> None:
        findings.append(Finding(code, key, message, _severity(code, severity_overrides), path, line, value))

    for key in sorted(reads - example_keys):
        use = next((u for u in scan.uses if u.key == key), None)
        add(
            "E001",
            key,
            "read by code but absent from the example file",
            use.path if use else None,
            use.line if use else None,
        )

    used_example_keys = reads | {u.key for u in scan.uses if u.kind == "write"}
    for key in sorted(example_keys - used_example_keys):
        add("E002", key, "present in the example file but not used by scanned code", str(example_path))

    for key in sorted((required_reads | required) - active_keys):
        use = next((u for u in scan.uses if u.key == key and u.kind == "required"), None)
        # A code default makes the read optional, but explicit config-required always wins.
        has_default = any(u.key == key and u.default is not None for u in scan.uses)
        if key in required or not has_default:
            add(
                "E003",
                key,
                "required read is missing from the active env file",
                use.path if use else None,
                use.line if use else None,
            )

    for key in sorted(active_keys - example_keys):
        add(
            "E004",
            key,
            "present in the active env file but absent from the example",
            str(active_env_path) if active_env_path else None,
        )

    for key in sorted((ci_keys - example_keys) | (example_keys - ci_keys)):
        add(
            "E005",
            key,
            "CI/config inventory differs from the example file",
            next((p for p, keys in ci_files.items() if key in keys), None),
        )

    # Report spelling pairs across inventories; canonical matches are high-confidence.
    inventory_groups = [example_keys, active_keys, ci_keys, reads]
    seen_pairs: set[tuple[str, str]] = set()
    all_keys = sorted(set().union(*inventory_groups))
    for index, left in enumerate(all_keys):
        for right in all_keys[index + 1 :]:
            if left == right:
                continue
            canonical_match = _canonical_key(left) == _canonical_key(right)
            ratio = difflib.SequenceMatcher(None, left.lower(), right.lower()).ratio()
            if not canonical_match and ratio < 0.78:
                continue
            if not any(left in group and right in group for group in inventory_groups):
                continue
            pair = (left, right)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            add("E007", f"{left}/{right}", "similar environment names may refer to the same setting")

    # A non-empty example value that conflicts with a code default may be stale documentation.
    for key in sorted(example_keys & reads):
        example_value = example.get(key, "").strip()
        if not example_value:
            continue
        for use in scan.uses:
            if use.key == key and use.default is not None:
                default = use.default.strip("'\"")
                if default and default != example_value:
                    add("E008", key, "example value differs from a code default", use.path, use.line)
                    break

    # Only flag suspicious values in git-tracked dotenv files; never print them by default.
    env_candidates = set(_scandir_glob(root, ".env*"))
    env_candidates.update(p for p in _scandir_glob(root, "**/.env*") if p.is_file())
    for path in sorted(p for p in env_candidates if p.is_file()):
        if path.name in {".env.example", ".env.sample"} or path.name.endswith(".example"):
            continue
        if not _git_tracked(root, path):
            continue
        for key, value in parse_dotenv(path).items():
            if _looks_secret(value):
                add(
                    "E006",
                    key,
                    "tracked dotenv file contains a value that looks like a live secret",
                    str(path),
                    value=value,
                )

    # Inline suppression: # env-audit: ignore E001,E002. Match the finding's file/line.
    findings = [finding for finding in findings if not _is_suppressed(root, finding)]
    return findings, scan, example, active, ci_files


def _is_suppressed(root: Path, finding: Finding) -> bool:
    if not finding.path:
        return False
    path = Path(finding.path)
    if not path.is_absolute():
        path = root / path
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    if finding.line is not None:
        indexes = [finding.line - 1]
    else:
        indexes = range(len(lines))
    for index in indexes:
        if 0 <= index < len(lines):
            match = re.search(r"env-audit:\s*ignore\s+([A-Z0-9,\s]+)", lines[index])
            if match and finding.code in re.split(r"[,\s]+", match.group(1).strip()):
                return True
    return False


def _load_config(root: Path) -> dict[str, Any]:
    import tomllib

    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return {}
    try:
        with pyproject.open("rb") as stream:
            return tomllib.load(stream).get("tool", {}).get("env-audit", {})
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def _show_findings(findings: list[Finding], fmt: str, show_values: bool = False) -> None:
    if fmt == "json":
        rows = []
        for finding in findings:
            row = asdict(finding)
            if not show_values:
                row.pop("value", None)
            rows.append(row)
        print(json.dumps(rows, indent=2))
    elif fmt == "markdown":
        print("| Code | Severity | Key | Finding | Location |")
        print("|---|---|---|---|---|")
        for finding in findings:
            location = finding.path or ""
            if finding.line:
                location += f":{finding.line}"
            message = finding.message
            if show_values and finding.value is not None:
                message += f" (`{finding.value}`)"
            print(f"| {finding.code} | {finding.severity} | `{finding.key}` | {message} | {location} |")
    else:
        if not findings:
            print("No findings.")
            return
        for finding in findings:
            location = (
                f" ({finding.path}:{finding.line})" if finding.line else (f" ({finding.path})" if finding.path else "")
            )
            suffix = f" value={finding.value!r}" if show_values and finding.value else ""
            print(f"{finding.code} [{finding.severity}] {finding.key}: {finding.message}{location}{suffix}")


def _check_command(args: argparse.Namespace) -> int:
    root = Path.cwd()
    config = _load_config(root)
    example = Path(args.example or config.get("example", ".env.example"))
    active_env = Path(args.env) if args.env else (Path(".env") if Path(".env").exists() else None)
    source = Path(args.source or ".")
    required = set(config.get("required", []))
    ignores = set(config.get("ignore", []))
    overrides = dict(config.get("severity", {}))

    findings, scan, _, _, _ = reconcile(root, example, active_env, source, required, ignores, overrides)
    _show_findings(findings, args.format, args.show_values)
    for warning in scan.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    if scan.dynamic:
        print("Unverifiable dynamic environment keys:", file=sys.stderr)
        for item in scan.dynamic:
            print(f"  {item['path']}:{item['line']}", file=sys.stderr)

    failing = {"E001", "E003", "E006"}
    if args.strict:
        failing.update({"E002", "E004", "E005", "E007", "E008"})
    return 1 if any(f.code in failing and f.severity in {"error", "warning"} for f in findings) else 0


def _scan_all(sources: list):
    result = ScanResult()
    for source in sources:
        part = scan_python(source)
        result.uses.extend(part.uses)
        result.dynamic.extend(part.dynamic)
        result.warnings.extend(part.warnings)
    return result


def _scan_command(args: argparse.Namespace) -> int:
    result = _scan_all([Path(p) for p in getattr(args, "paths", [])] or [Path(args.source)])
    if args.format == "json":
        print(
            json.dumps(
                {"uses": [asdict(use) for use in result.uses], "dynamic": result.dynamic, "warnings": result.warnings},
                indent=2,
            )
        )
    else:
        for use in result.uses:
            default = f" default={use.default}" if use.default is not None else ""
            print(f"{use.kind:8} {use.key:30} {use.path}:{use.line}{default}")
        if result.dynamic:
            print("\nUnverifiable dynamic keys:")
            for item in result.dynamic:
                print(f"  {item['path']}:{item['line']}")
    for warning in result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    return 0


def _diff_command(args: argparse.Namespace) -> int:
    left, right = parse_dotenv(Path(args.left)), parse_dotenv(Path(args.right))
    left_only = sorted(left.keys() - right.keys())
    right_only = sorted(right.keys() - left.keys())
    common = sorted(left.keys() & right.keys())
    print(f"Only in {args.left}:")
    for key in left_only:
        print(f"  {key}")
    print(f"Only in {args.right}:")
    for key in right_only:
        print(f"  {key}")
    if not args.keys_only:
        changed = [key for key in common if left[key] != right[key]]
        print("Values differ for:")
        for key in changed:
            if args.show_values:
                print(f"  {key}: {left[key]!r} -> {right[key]!r}")
            else:
                print(f"  {key}")
    return 0


def _init_command(args: argparse.Namespace) -> int:
    target = Path(args.output)
    if target.exists() and not args.force:
        print(f"{target} already exists; pass --force to replace it.", file=sys.stderr)
        return 2

    scan = _scan_all([Path(p) for p in getattr(args, "paths", [])] or [Path(args.source)])
    current = parse_dotenv(Path(args.env)) if args.env and Path(args.env).exists() else {}
    uses_by_key: dict[str, list[Use]] = {}
    for use in scan.uses:
        if use.kind in {"required", "optional"}:
            uses_by_key.setdefault(use.key, []).append(use)

    lines = [
        "# Generated by env-audit. Review before committing.",
        "# Values from the active .env are intentionally not copied.",
        "",
    ]
    for key in sorted(uses_by_key):
        uses = uses_by_key[key]
        first = uses[0]
        locations = ", ".join(f"{u.path}:{u.line}" for u in uses[:3])
        if len(uses) > 3:
            locations += ", ..."
        lines.append(f"# used in {locations}")
        default = next((u.default for u in uses if u.default is not None), None)
        if default is not None:
            lines.append(f"# code default: {default}")
            value = default.strip("'\"")
        else:
            value = ""
        if key in current:
            lines.append("# present in active env; value omitted for safety")
        lines.append(f"{key}={value}")
        lines.append("")

    if scan.dynamic:
        lines.extend([
            "# Unverifiable dynamic environment access:",
            *[f"# {item['path']}:{item['line']}" for item in scan.dynamic],
        ])

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    print(f"Wrote {target} with {len(uses_by_key)} keys.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="env-audit")
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", help="reconcile code, dotenv, and CI inventories")
    check.add_argument("-e", "--example")
    check.add_argument("-E", "--env")
    check.add_argument("-s", "--source")
    check.add_argument("-S", "--strict", action="store_true")
    check.add_argument("-f", "--format", choices=("text", "json", "markdown"), default="text")
    check.add_argument("--show-values", action="store_true")
    check.add_argument("-y", "--yes", action="store_true")
    check.set_defaults(func=_check_command)

    scan = sub.add_parser("scan", help="extract environment usage from Python")
    scan.add_argument("paths", nargs="*", default=[], metavar="PATH", help="source director(ies) (default: --source)")
    scan.add_argument("-o", "--source", default=".")
    scan.add_argument("-r", "--redact", action="store_true", help="reserved; values are not emitted")
    scan.add_argument("-F", "--format", choices=("text", "json"), default="text")
    scan.set_defaults(func=_scan_command)

    diff = sub.add_parser("diff", help="compare two dotenv files")
    diff.add_argument("left")
    diff.add_argument("right")
    diff.add_argument("-k", "--keys-only", action="store_true")
    diff.add_argument("-H", "--show-values", action="store_true")
    diff.add_argument("-Y", "--yes", action="store_true")
    diff.set_defaults(func=_diff_command)

    report = sub.add_parser("report", help="write a reconciliation report")
    report.add_argument("-O", "--format", choices=("text", "json", "markdown"), default="markdown")
    report.add_argument("-x", "--example")
    report.add_argument("-n", "--env")
    report.add_argument("-u", "--source")
    report.add_argument("-w", "--show-values", action="store_true")
    report.add_argument("--yes", action="store_true")
    report.set_defaults(func=_check_command)

    init = sub.add_parser("init", help="generate an example dotenv file from code usage")
    init.add_argument("paths", nargs="*", default=[], metavar="PATH", help="source director(ies) (default: --source)")
    init.add_argument("-U", "--source", default=".")
    init.add_argument("-N", "--env", default=".env")
    init.add_argument("-t", "--output", default=".env.example")
    init.add_argument("-R", "--force", action="store_true")
    init.set_defaults(func=_init_command)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if getattr(args, "show_values", False) and not getattr(args, "yes", False):
        parser.error("--show-values requires --yes")

    try:
        return args.func(args)
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
