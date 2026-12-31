#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: env_audit.py -- "env-audit", a static analyzer that
reconciles Python code's environment-variable usage (AST) against .env, .env.example, and CI
configs, with three subcommands: check (findings), scan (usage table), init (generate
.env.example).

PURPOSE & SCOPE
- Single-file Python 3.11+ CLI (shebang "#!/data/data/com.termux/files/usr/bin/env python").
  Dependencies: loguru (configured at import: logger.remove(); logger.add(sys.stderr,
  level=os.environ.get("LOGURU_LEVEL", "INFO"), format "<green>{time:HH:mm:ss}</green> |
  <level>{level: <8}</level> | <level>{message}</level>")) and a sibling module dh providing
  atomic_write(path, text) for output files.
- Must include the shared repo helper _scandir_glob(root: pathlib.Path, pattern: str, *,
  recursive: bool = False) -> Iterator[pathlib.Path]: drop-in for Path.glob()/rglob() (same
  semantics for *, ?, [...], whole-component **, dotfiles matched, ** never descends
  symlinked dirs) implemented with os.scandir(); raises NotImplementedError for leading "/",
  ValueError for embedded "**" components and for an empty non-recursive pattern.
- Analysis is static and read-only except the init subcommand, which writes .env.example via
  atomic_write.

PUBLIC INTERFACE (exact)
- Constants: DEFAULT_IGNORE: set[str] = {PATH, HOME, PWD, SHELL, VIRTUAL_ENV, LANG, TERM,
  TMPDIR, TZ, USER, LOGNAME}; SECRET_PREFIXES: tuple[str, ...] = ("sk_live_", "ghp_", "AKIA",
  "-----BEGIN", "xoxb-", "ghs_"); HIGH_ENTROPY_MIN_LEN: int = 20.
- @dataclass UsageRecord(key: str, source_file: str, line: int, is_read: bool, is_write:
  bool, default: str | None = None, is_dynamic: bool = False, suppressions: set[str] =
  field(default_factory=set)).
- @dataclass Finding(code: str, message: str, severity: str, key: str | None = None, file:
  str | None = None, line: int | None = None).
- parse_dotenv(content: str) -> dict[str, str]: tolerant parser -- skip blank lines and
  comments; strip an "export " prefix; skip lines without "="; key/value via partition("=")
  then strip; values wrapped in matching quotes strip the quotes and may span multiple
  physical lines until the closing quote; ${VAR} placeholders interpolate from keys already
  parsed in this file, then os.environ, else empty string.
- class UsageVisitor(ast.NodeVisitor) with __init__(self, filepath: str) -> None and
  self.usages: list[UsageRecord]:
  - visit_Subscript: detect os.environ[...] (Attribute os.environ on a Name) and bare
  environ[...] / env[...] (Name in ("environ", "env")) -> _handle_env_access; always
  generic_visit.
  - visit_Call: recognize os.getenv(...) and os.environ(...)-style Attribute calls on the os
  module, os.environ.get(...) (Attribute .get on Attribute .environ) as "environ_get", and a
  bare Name getenv -> _handle_call_access; always generic_visit.
  - _handle_env_access(node: ast.Subscript): key from the slice via _extract_key; is_write
  when ctx is Store, is_read otherwise (Load/Del); record key or "<dynamic>".
  - _handle_call_access(node: ast.Call): first argument is the key; a second argument becomes
  the default via ast.literal_eval (str()) falling back to the literal string
  "<expression>" on any exception; reads only.
  - _extract_key(node: ast.AST) -> tuple[str | None, bool]: str Constant -> (value, False);
  ast.JoinedStr -> ("<dynamic-fstring>", True); anything else -> (None, True).
- scan_python_file(filepath: pathlib.Path) -> list[UsageRecord]: read UTF-8, ast.parse,
  visit; then for every usage whose 1-based line exists, scan that source line for
  "# env-audit: ignore" and collect every E\d{3} code appearing after the word "ignore" into
  usage.suppressions; any exception prints "Warning: Failed to parse {filepath}: {e}" to
  stderr and returns [].
- scan_ci_files(root: pathlib.Path) -> set[str]: keys from .github/workflows/*.yml and
  *.yaml (non-recursive glob), root-level docker-compose*.yml / docker-compose*.yaml, and
  root-level Dockerfile* files.
- _extract_keys_from_text(content: str) -> set[str]: three extractors -- (a) indented
  KEY:VALUE lines inside "(?:ENV|env):" blocks; (b) lines matching ^\s*([A-Z0-9_]+): whose
  value starts with "${{ secrets." or "$" (keys longer than 1 char); (c) ${VAR} and
  ${VAR:-default} interpolations ([A-Z0-9_]+ names).
- _extract_keys_from_dockerfile(content: str) -> set[str]: for lines starting "ENV " or
  "ARG ", take the token before "=" from each following whitespace-separated part.
- check_secrets(root: pathlib.Path, env_path: pathlib.Path) -> list[Finding]: empty when the
  .env is absent; determine git-tracking via subprocess "git ls-files --error-unmatch
  {relpath}" with cwd=root (any failure -> not tracked); for each non-comment KEY=VALUE line
  strip quotes from the value and flag E006 (severity "error", message "Value for '{key}'
  looks like a live secret and the .env file is git-tracked!") when the file IS tracked and
  the value starts with a SECRET_PREFIXES entry or is a high-entropy candidate (length >= 20,
  does not start with "http", contains no space).
- reconcile(code_usages, example_env, active_env, ci_keys, ignore_keys, severity_map) ->
  list[Finding], emitting (code, default severity, message template):
  - E001 (error): "Key '{k}' is read by code but absent from .env.example" -- non-dynamic
  read keys not in example_env, unless the key is ignored or an E001 suppression exists for
  that key.
  - E002 (warning): "Key '{k}' is in .env.example but never read in code".
  - E003 (error): "Key '{k}' is read with no default and missing from active .env" -- per
  usage with no default whose key is in neither the active .env nor os.environ, unless an
  E003 suppression covers that key; carries file/line.
  - E004 (info): "Key '{k}' is present in .env but not in .env.example (likely local-only)".
  - E005 (warning): "Key '{k}' is present in CI config but absent from .env.example".
  - E007 (warning): "Potential fuzzy spelling conflict between '{k1}' and '{k2}'" -- every
  unordered pair of known keys (example_env + active_env + read keys) that collide after
  removing underscores and lowercasing, each pair reported once (pair sorted k1 <= k2),
  key reported as "{k1}/{k2}".
  severity_map overrides the default severity per code.
- _build_parser() -> argparse.ArgumentParser; main() -> None; __main__ guard:
  raise SystemExit(main()).

CLI SURFACE (argparse; description "env-audit: Reconcile .env, .env.example, CI, and Python
code."; subparsers dest="command", optional)
- check: help "Auto-discover and check environment configuration"; -e/--example default
  ".env.example"; -E/--env default ".env"; -s/--strict store_true default False.
- scan: help "Generate usage table from source code alone"; positional paths nargs "*"
  default [] metavar PATH, help "source director(ies) (default: --source)"; -S/--source
  default "."; -r/--redact store_true default False (accepted for compatibility; accepted
  but has no effect).
- init: help "Propose a .env.example from code + current .env"; -o/--output default
  ".env.example".

COMMAND SEMANTICS (main; root is always the current directory)
- scan: scan_dirs = positional paths or [root / args.source]; walk each recursively for
  "*.py" via _scandir_glob, skipping any file with ".venv" or "venv" in its parts; print
  "Scanned {dirs ', '-joined}, found {n} environment variable usages:" then one line per
  usage: " - {key} at {file}:{line}" plus " (default: {default})" when a default exists.
- init: scan the whole root the same way; parse the existing .env when present; keys =
  non-dynamic usage keys union active .env keys; write (atomic_write) to root / args.output
  a file starting "# Auto-generated by env-audit init\n" then "{key}={value}\n" lines for
  sorted keys excluding DEFAULT_IGNORE, where value is the active .env value or
  "placeholder"; print "Generated {out_path} with {len(keys)} keys.".
- check: example/active env dicts parse from the configured files when they exist (else {});
  collect usages from recursive "*.py" skipping .venv, venv, AND tests path parts; ci_keys =
  scan_ci_files; findings = reconcile(..., ignore_keys=DEFAULT_IGNORE, severity_map={"E002":
  "warning", "E007": "warning"}) extended by check_secrets; print "=== env-audit check
  results ===", "Files scanned: Python files, CI workflows, {example}, {env}", "Total
  findings: {n}" plus a blank line, then per finding "[{code}] ({SEVERITY}) {message}";
  exit 1 when any finding has severity "error" or (--strict and any findings), else 0.
- No subcommand: argparse allows omission; main falls through and exits 0.

EDGE CASES & ERROR HANDLING
- Unparseable/unreadable Python files warn on stderr and contribute no usages; they never
  abort a run.
- Missing .env / .env.example behave as empty dicts; check_secrets no-ops without .env.
- git absence or an untracked .env simply disables the E006 secret check.
- Dynamic keys (f-strings, variables, "<dynamic>") are reported in scan output but excluded
  from all reconciliation rules.
- Inline "# env-audit: ignore" comments (optionally carrying E-codes like E001) suppress the
  matching finding codes for that key.

NON-FUNCTIONAL
- Deterministic: sorted key iteration for init output and conflict pairs; stable finding
  order (E001-E005 groups, then E007, then secrets appended last).
- .env.example generation uses atomic_write; no other writes.
- Pure-stdlib analysis (ast, re) besides loguru/dh; runs anywhere Python 3.11+ runs,
  including Termux."""

from __future__ import annotations
import argparse
import ast
from dataclasses import dataclass, field
from fnmatch import translate
import os
import pathlib
import re
import sys
from typing import TYPE_CHECKING, Any

from dh import atomic_write
from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Iterator


def _scandir_glob(root: pathlib.Path, pattern: str, *, recursive: bool = False) -> Iterator[pathlib.Path]:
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

    def iter_dirs(directory: pathlib.Path) -> Iterator[pathlib.Path]:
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

    def select(directory: pathlib.Path, remaining: list[str]) -> Iterator[pathlib.Path]:
        if not remaining or not remaining[0]:
            yield directory
            return
        part, rest = remaining[0], remaining[1:]
        if part == "**":
            if "**" in rest:
                seen: set[pathlib.Path] = set()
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


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

DEFAULT_IGNORE: set[str] = {
    "PATH",
    "HOME",
    "PWD",
    "SHELL",
    "VIRTUAL_ENV",
    "LANG",
    "TERM",
    "TMPDIR",
    "TZ",
    "USER",
    "LOGNAME",
}
SECRET_PREFIXES: tuple[str, ...] = ("sk_live_", "ghp_", "AKIA", "-----BEGIN", "xoxb-", "ghs_")
HIGH_ENTROPY_MIN_LEN: int = 20


@dataclass
class UsageRecord:
    "Store key, source_file, line, is_read, is_write and related state."

    key: str
    source_file: str
    line: int
    is_read: bool
    is_write: bool
    default: str | None = None
    is_dynamic: bool = False
    suppressions: set[str] = field(default_factory=set)


@dataclass
class Finding:
    "Store code, message, severity, key, file and related state."

    code: str
    message: str
    severity: str
    key: str | None = None
    file: str | None = None
    line: int | None = None


def parse_dotenv(content: str) -> dict[str, str]:
    """Tolerant dotenv parser handling export prefixes, quotes, multi-line, and ${VAR} interpolation."""
    env: dict[str, str] = {}
    lines = content.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip()
        if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
            quote = val[0]
            val = val[1:-1]
            while not val.endswith(quote) and i < len(lines):
                next_line = lines[i]
                i += 1
                val += "\n" + next_line
            if val.endswith(quote):
                val = val[:-1]

        def replace_var(match: re.Match[str]) -> str:
            var_name = match.group(1)
            return env.get(var_name, os.environ.get(var_name, ""))

        val = re.sub(r"\$\{([^}^{]+)\}", replace_var, val)
        env[key] = val
    return env


class UsageVisitor(ast.NodeVisitor):
    def __init__(self, filepath: str) -> None:
        "Initialize the instance state from the supplied arguments."
        self.filepath = filepath
        self.usages: list[UsageRecord] = []

    def visit_Subscript(self, node: ast.Subscript) -> Any:
        """Visit Subscript nodes."""
        if isinstance(node.value, ast.Attribute) and isinstance(node.value.value, ast.Name):
            if node.value.value.id == "os" and node.value.attr == "environ":
                self._handle_env_access(node)
        elif isinstance(node.value, ast.Name) and node.value.id in ("environ", "env"):
            self._handle_env_access(node)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> Any:
        """Visit Call nodes."""
        func_name = ""
        if isinstance(node.func, ast.Attribute):
            if (
                isinstance(node.func.value, ast.Name)
                and node.func.value.id == "os"
                and node.func.attr in ("getenv", "environ")
            ):
                func_name = node.func.attr
            elif (
                node.func.attr == "get"
                and isinstance(node.func.value, ast.Attribute)
                and node.func.value.attr == "environ"
            ):
                func_name = "environ_get"
        elif isinstance(node.func, ast.Name) and node.func.id == "getenv":
            func_name = "getenv"
        if func_name:
            self._handle_call_access(node)
        self.generic_visit(node)

    def _handle_env_access(self, node: ast.Subscript) -> None:
        slice_node = node.slice
        key, is_dynamic = self._extract_key(slice_node)
        is_write = isinstance(node.ctx, ast.Store)
        is_read = isinstance(node.ctx, (ast.Load, ast.Del)) or not is_write
        self.usages.append(
            UsageRecord(
                key=key or "<dynamic>",
                source_file=self.filepath,
                line=getattr(node, "lineno", 0),
                is_read=is_read,
                is_write=is_write,
                is_dynamic=is_dynamic,
            )
        )

    def _handle_call_access(self, node: ast.Call) -> None:
        if not node.args:
            return
        key, is_dynamic = self._extract_key(node.args[0])
        default = None
        if len(node.args) > 1:
            try:
                default = str(ast.literal_eval(node.args[1]))
            except Exception:
                default = "<expression>"
        self.usages.append(
            UsageRecord(
                key=key or "<dynamic>",
                source_file=self.filepath,
                line=getattr(node, "lineno", 0),
                is_read=True,
                is_write=False,
                default=default,
                is_dynamic=is_dynamic,
            )
        )

    def _extract_key(self, node: ast.AST) -> tuple[str | None, bool]:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value, False
        elif isinstance(node, ast.JoinedStr):
            return "<dynamic-fstring>", True
        return None, True


def scan_python_file(filepath: pathlib.Path) -> list[UsageRecord]:
    "Scan python file."
    try:
        content = filepath.read_text(encoding="utf-8")
        tree = ast.parse(content, filename=str(filepath))
        visitor = UsageVisitor(str(filepath))
        visitor.visit(tree)
        lines = content.splitlines()
        for usage in visitor.usages:
            if 0 < usage.line <= len(lines):
                line_text = lines[usage.line - 1]
                if "# env-audit: ignore" in line_text:
                    parts = line_text.split("ignore")
                    if len(parts) > 1:
                        codes = re.findall(r"E\d{3}", parts[1])
                        usage.suppressions.update(codes)
        return visitor.usages
    except Exception as e:
        print(f"Warning: Failed to parse {filepath}: {e}", file=sys.stderr)
        return []


def scan_ci_files(root: pathlib.Path) -> set[str]:
    "Scan ci files."
    keys: set[str] = set()
    wf_dir = root / ".github" / "workflows"
    if wf_dir.exists():
        for yml in list(_scandir_glob(wf_dir, "*.yml")) + list(_scandir_glob(wf_dir, "*.yaml")):
            keys.update(_extract_keys_from_text(yml.read_text(errors="ignore")))
    for compose_file in list(_scandir_glob(root, "docker-compose*.yml")) + list(
        _scandir_glob(root, "docker-compose*.yaml")
    ):
        keys.update(_extract_keys_from_text(compose_file.read_text(errors="ignore")))
    for dockerfile in _scandir_glob(root, "Dockerfile*"):
        keys.update(_extract_keys_from_dockerfile(dockerfile.read_text(errors="ignore")))
    return keys


def _extract_keys_from_text(content: str) -> set[str]:
    keys: set[str] = set()
    env_lines = re.findall(r"(?:ENV|env):\s*\n((?:\s+[\w_-]+[:=].*\n)+)", content)
    for block in env_lines:
        for line in block.splitlines():
            part = line.strip().split(":")[0].split("=")[0].strip()
            if part and not part.startswith("#"):
                keys.add(part)
    matches = re.findall(r"^\s*([A-Z0-9_]+):\s*(?:\$\{\{\s*secrets\.|\$)?", content, re.MULTILINE)
    for m in matches:
        if len(m) > 1:
            keys.add(m)
    vars_found = re.findall(r"\$\{([A-Z0-9_]+)(?::-[^}]*)?\}", content)
    keys.update(vars_found)
    return keys


def _extract_keys_from_dockerfile(content: str) -> set[str]:
    keys: set[str] = set()
    for line in content.splitlines():
        line = line.strip()
        if line.startswith(("ENV ", "ARG ")):
            parts = line.split()[1:]
            for p in parts:
                key = p.split("=")[0]
                if key:
                    keys.add(key)
    return keys


def check_secrets(root: pathlib.Path, env_path: pathlib.Path) -> list[Finding]:
    "Check secrets."
    import subprocess

    findings: list[Finding] = []
    if not env_path.exists():
        return findings
    is_tracked = False
    try:
        res = subprocess.run(
            ["git", "ls-files", "--error-unmatch", str(env_path.relative_to(root))],
            cwd=root,
            capture_output=True,
            text=True,
        )
        if res.returncode == 0:
            is_tracked = True
    except Exception:
        pass
    content = env_path.read_text(errors="ignore")
    for line_no, line in enumerate(content.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            k, _, v = line.partition("=")
            v = v.strip().strip('"').strip("'")
            has_prefix = any(v.startswith(p) for p in SECRET_PREFIXES)
            is_entropy = len(v) >= HIGH_ENTROPY_MIN_LEN and not v.startswith("http") and " " not in v
            if is_tracked and (has_prefix or is_entropy):
                findings.append(
                    Finding(
                        code="E006",
                        message=f"Value for '{k.strip()}' looks like a live secret and the .env file is git-tracked!",
                        severity="error",
                        key=k.strip(),
                        file=str(env_path),
                        line=line_no,
                    )
                )
    return findings


def reconcile(
    code_usages: list[UsageRecord],
    example_env: dict[str, str],
    active_env: dict[str, str],
    ci_keys: set[str],
    ignore_keys: set[str],
    severity_map: dict[str, str],
) -> list[Finding]:
    findings: list[Finding] = []
    read_keys = {u.key for u in code_usages if u.is_read and not u.is_dynamic}
    all_code_keys = {u.key for u in code_usages if not u.is_dynamic}
    for k in read_keys:
        if k in ignore_keys:
            continue
        if k not in example_env:
            suppressed = any("E001" in u.suppressions for u in code_usages if u.key == k)
            if not suppressed:
                sev = severity_map.get("E001", "error")
                findings.append(
                    Finding(
                        code="E001",
                        message=f"Key '{k}' is read by code but absent from .env.example",
                        severity=sev,
                        key=k,
                    )
                )
    for k in example_env:
        if k in ignore_keys:
            continue
        if k not in all_code_keys:
            sev = severity_map.get("E002", "warning")
            findings.append(
                Finding(
                    code="E002", message=f"Key '{k}' is in .env.example but never read in code", severity=sev, key=k
                )
            )
    for u in code_usages:
        if u.is_read and not u.is_dynamic and u.key not in ignore_keys:
            if u.default is None and u.key not in active_env and u.key not in os.environ:
                if not any("E003" in u.suppressions for u in code_usages if u.key == u.key):
                    sev = severity_map.get("E003", "error")
                    findings.append(
                        Finding(
                            code="E003",
                            message=f"Key '{u.key}' is read with no default and missing from active .env",
                            severity=sev,
                            key=u.key,
                            file=u.source_file,
                            line=u.line,
                        )
                    )
    for k in active_env:
        if k in ignore_keys:
            continue
        if k not in example_env:
            sev = severity_map.get("E004", "info")
            findings.append(
                Finding(
                    code="E004",
                    message=f"Key '{k}' is present in .env but not in .env.example (likely local-only)",
                    severity=sev,
                    key=k,
                )
            )
    for k in ci_keys:
        if k in ignore_keys:
            continue
        if k not in example_env:
            sev = severity_map.get("E005", "warning")
            findings.append(
                Finding(
                    code="E005",
                    message=f"Key '{k}' is present in CI config but absent from .env.example",
                    severity=sev,
                    key=k,
                )
            )
    all_known = list(example_env.keys()) + list(active_env.keys()) + list(read_keys)
    seen: set[tuple[str, str]] = set()
    for k1 in all_known:
        for k2 in all_known:
            if k1 != k2 and k1.replace("_", "").lower() == k2.replace("_", "").lower():
                pair = (k1, k2) if k1 <= k2 else (k2, k1)
                if pair not in seen:
                    seen.add(pair)
                    sev = severity_map.get("E007", "warning")
                    findings.append(
                        Finding(
                            code="E007",
                            message=f"Potential fuzzy spelling conflict between '{k1}' and '{k2}'",
                            severity=sev,
                            key=f"{k1}/{k2}",
                        )
                    )
    return findings


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="env-audit: Reconcile .env, .env.example, CI, and Python code.")
    subparsers = parser.add_subparsers(dest="command")
    sub_0 = subparsers.add_parser("check", help="Auto-discover and check environment configuration")
    sub_0.add_argument("-e", "--example", default=".env.example")
    sub_0.add_argument("-E", "--env", default=".env")
    sub_0.add_argument("-s", "--strict", action="store_true", default=False)
    sub_1 = subparsers.add_parser("scan", help="Generate usage table from source code alone")
    sub_1.add_argument("paths", nargs="*", default=[], metavar="PATH", help="source director(ies) (default: --source)")
    sub_1.add_argument("-S", "--source", default=".")
    sub_1.add_argument("-r", "--redact", action="store_true", default=False)
    sub_2 = subparsers.add_parser("init", help="Propose a .env.example from code + current .env")
    sub_2.add_argument("-o", "--output", default=".env.example")
    return parser


def main() -> None:
    "Run the command-line interface."
    parser = _build_parser()
    args = parser.parse_args()
    root = pathlib.Path()
    if args.command == "scan":
        scan_dirs = [pathlib.Path(p) for p in getattr(args, "paths", [])] or [root / args.source]
        usages = []
        for source_dir in scan_dirs:
            for py_file in _scandir_glob(source_dir, "*.py", recursive=True):
                if ".venv" in py_file.parts or "venv" in py_file.parts:
                    continue
                usages.extend(scan_python_file(py_file))
        print(f"Scanned {', '.join(str(d) for d in scan_dirs)}, found {len(usages)} environment variable usages:")
        for u in usages:
            val_str = f" (default: {u.default})" if u.default else ""
            print(f" - {u.key} at {u.source_file}:{u.line}{val_str}")
        return
    if args.command == "init":
        source_dir = root
        usages = []
        for py_file in _scandir_glob(source_dir, "*.py", recursive=True):
            if ".venv" in py_file.parts or "venv" in py_file.parts:
                continue
            usages.extend(scan_python_file(py_file))
        active_env = {}
        env_file = root / ".env"
        if env_file.exists():
            active_env = parse_dotenv(env_file.read_text())
        keys = {u.key for u in usages if not u.is_dynamic} | set(active_env.keys())
        lines = ["# Auto-generated by env-audit init\n"]
        for k in sorted(keys):
            if k in DEFAULT_IGNORE:
                continue
            default_val = active_env.get(k, "placeholder")
            lines.append(f"{k}={default_val}\n")
        out_path = root / args.output
        atomic_write(out_path, "".join(lines))
        print(f"Generated {out_path} with {len(keys)} keys.")
        return
    if args.command == "check":
        example_path = root / args.example
        env_path = root / args.env
        example_env = parse_dotenv(example_path.read_text()) if example_path.exists() else {}
        active_env = parse_dotenv(env_path.read_text()) if env_path.exists() else {}
        usages = []
        for py_file in _scandir_glob(root, "*.py", recursive=True):
            if ".venv" in py_file.parts or "venv" in py_file.parts or "tests" in py_file.parts:
                continue
            usages.extend(scan_python_file(py_file))
        ci_keys = scan_ci_files(root)
        secret_findings = check_secrets(root, env_path)
        findings = reconcile(
            code_usages=usages,
            example_env=example_env,
            active_env=active_env,
            ci_keys=ci_keys,
            ignore_keys=DEFAULT_IGNORE,
            severity_map={"E002": "warning", "E007": "warning"},
        )
        findings.extend(secret_findings)
        print("=== env-audit check results ===")
        print(f"Files scanned: Python files, CI workflows, {args.example}, {args.env}")
        print(f"Total findings: {len(findings)}\n")
        has_errors = False
        for f in findings:
            print(f"[{f.code}] ({f.severity.upper()}) {f.message}")
            if f.severity == "error":
                has_errors = True
        if has_errors or (args.strict and findings):
            sys.exit(1)
        sys.exit(0)


if __name__ == "__main__":
    raise SystemExit(main())
