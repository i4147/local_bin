#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: repro.py -- "repro", a CLI that runs a local command, captures
its bounded stdout/stderr, and produces a redacted, shareable Markdown report (optionally
wrapped in a ZIP) with git/dependency/environment context, plus a hardened "inspect"
subcommand that safely prints report.md from such archives.

PURPOSE & SCOPE
- Single-file Python 3.11+ CLI (shebang "#!/data/data/com.termux/files/usr/bin/env python");
  stdlib only. Subcommands: run (default workflow) and inspect; a "subcommand" is required.
- Exit-code contract (documented in the module docstring AND the argparse epilog): 0 command
  succeeded; 1-125 the command's exit code unchanged; 126 command could not start; 127
  executable not found; 128+N terminated by signal N; 130 interrupted (Ctrl-C); 2 repro's own
  argument/output/inspection errors. The epilog text uses an en dash chr(8211) in "1-125"
  (rendered "1" + chr(8211) + "125").
- Privacy posture: heuristic secret redaction is ON by default; --no-redact is an explicit
  opt-out; reports are written with 0600 permissions and never overwrite without --force.

PUBLIC INTERFACE (exact)
- Constants: OUTPUT_LIMIT_BYTES: int = 1_048_576 (per stream); DEPENDENCY_FILE_LIMIT_BYTES:
  int = 262_144; ENV_VALUE_LIMIT_BYTES: int = 8_192; MAX_ARCHIVE_REPORT_BYTES: int =
  10 * 1024 * 1024; GIT_TIMEOUT_SECONDS: float = 3.0; DEPENDENCY_FILES: tuple = (pyproject.
  toml, requirements.txt, requirements-dev.txt, requirements-test.txt, Pipfile, Pipfile.lock,
  poetry.lock, uv.lock, pdm.lock, setup.cfg, setup.py, tox.ini); ENV_KEY_RE = ^[A-Za-z_]
  [A-Za-z0-9_]*$; SECRET_OPTION_RE = (?i)(?:api[_-]?key|access[_-]?key|client[_-]?secret|
  secret|token|password|passwd|pwd|credential|private[_-]?key).
- REDACTION_PATTERNS: tuple of compiled regexes applied in order, each with a fixed
  replacement: (1) verbose+icase assignment pattern (\b(?:api[_-]?key|access[_-]?key|
  client[_-]?secret|secret|token|password|passwd|pwd|credential|private[_-]?key)\b\s*[:=]
  \s*)(["']?)([^\s,;'"<>]+) -> r"\1[REDACTED]"; (2) (?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]+ ->
  r"\1[REDACTED]"; (3) \b(AKIA)[A-Z0-9]{16}\b -> "[REDACTED TOKEN]"; (4)
  \b(gh[pousr]_[A-Za-z0-9_]{20,})\b -> "[REDACTED TOKEN]"; (5) (?is)-----BEGIN [^-]*PRIVATE
  KEY-----.*?-----END [^-]*PRIVATE KEY----- -> "[REDACTED PRIVATE KEY]"; (6)
  (?i)(https?://[^:/\s]+:)[^@/\s]+(@) -> r"\1[REDACTED]\2".
- @dataclass(frozen=True) CapturedStream(data: bytes, discarded_bytes: int).
- @dataclass(frozen=True) CommandResult(result_code: int, stdout: CapturedStream, stderr:
  CapturedStream, launch_error: str | None, interrupted: bool) -- result_code is the
  CLI-compatible code (127 missing executable, 126 other launch failures, 128+signal).
- redact_text(text: str, enabled: bool = True) -> str: identity when disabled; otherwise
  apply every REDACTION_PATTERNS pattern with its replacement.
- redact_arguments(arguments: Sequence[str], enabled: bool = True) -> list[str]: identity
  copy when disabled; otherwise: a "-...=value" argument whose key part matches
  SECRET_OPTION_RE becomes "{key}=[REDACTED]"; a "-..." argument matching SECRET_OPTION_RE
  is kept and the NEXT argument is replaced with "[REDACTED]"; every other argument passes
  through redact_text.
- _read_capped(stream: BinaryIO, limit: int, storage: bytearray, discarded: list[int]) ->
  None: read 64 KiB chunks until EOF, retaining at most `limit` bytes in storage and
  counting everything beyond it in discarded[0]; the child keeps running after the cap.
- _capture_command(arguments: Sequence[str]) -> CommandResult: subprocess.Popen with
  stdin=None, both pipes, shell=False. Launch errors map to 127 ("Command executable was
  not found." on FileNotFoundError), 126 ("Command could not be started because permission
  was denied." on PermissionError, "Command could not be started." on other OSError) with
  empty captures. Two daemon reader threads drain stdout/stderr via _read_capped. On
  KeyboardInterrupt during wait(): terminate the child, wait up to 3 s, then kill, and mark
  interrupted with code 130. Final result code: 130 when interrupted, 128 + abs(code) for
  negative return codes (signals), else the return code.
- _decode(data: bytes, redact: bool) -> str: UTF-8 decode with errors="replace", then
  redact_text.
- _fenced(text: str) -> str: a backtick fence longer than the longest backtick run in the
  text (minimum 3), text.rstrip() inside: "{fence}\n{text}\n{fence}".
- _stream_section(name: str, captured: CapturedStream, redact: bool) -> str: "## {name}\n\n
  {fenced text}"; when bytes were discarded append the notice "[repro truncated {n}
  additional bytes; the per-stream capture limit is {OUTPUT_LIMIT_BYTES} bytes.]"
- _git_context(cwd: Path) -> str: run (3 s timeout, DEVNULL stdin/stderr) "git branch
  --show-current" and "git rev-parse HEAD" (stdout capped at 4096 bytes, stripped, only when
  returncode 0 and nonempty), rendering "- **Branch:** `{value}`" / "- **Commit:**
  `{value}`" with redaction; then "git status --porcelain --untracked-files=no" renders
  "- **Tracked working-tree status:** changes detected" or "... clean" plus "- Untracked
  files are not included in this status."; no details -> "Unavailable (Git not found or not
  a repository).".
- _dependency_context(cwd: Path, redact: bool) -> str: for each DEPENDENCY_FILES name in the
  cwd: skip symlinks and non-files; read up to 256 KiB + 1 byte; truncated content gets
  "[repro truncated this dependency file at 256 KiB.]"; sections are "### `{filename}`\n\n
  {fenced}"; empty -> "No supported dependency files found.".
- _environment_context(keys: Sequence[str], redact: bool) -> str: no keys -> "Not collected.
  Use `--include-env KEY1,KEY2` to opt in."; per key: "[not set]" when missing from
  os.environ, else the value capped at 8 KiB (UTF-8 bytes) with " [truncated at 8 KiB]"
  appended when truncated, rendered as "- `{key}`: {fenced value}".
- _build_report(arguments, result: CommandResult, started_at: datetime, elapsed_seconds:
  float, include_env: Sequence[str], redact: bool) -> str: Markdown sections in order: "#
  Local command reproduction report"; a blockquote warning to review before sharing and that
  --no-redact disables redaction; "## Command" with the redacted argv as JSON (indent=2,
  ensure_ascii=False) and the shlex.join rendering, both fenced; "## Run" bullets:
  **Started:** ISO timestamp, **Elapsed:** "{:.3f} seconds", **Result code:**, **Python:**
  (sys.version first token, redacted), **Platform:** (platform.platform(), redacted),
  **Working directory:** fenced cwd; "## Git"; "## Selected environment variables"; "##
  Dependency files"; "## Standard output" and "## Standard error" via _stream_section; plus
  "## Launch note" (redacted launch_error) and "## Interruption" ("The run was interrupted.
  The child process was asked to stop.") when applicable; joined with "\n", rstripped, plus
  a final "\n".
- _safe_archive_name(name: str) -> bool: reject empty names, backslashes, absolute paths,
  empty/./.. components (PurePosixPath), and a ":" in the first component (drive-like).
- _make_archive(report: str) -> bytes: in-memory ZIP (ZIP_DEFLATED) with a single
  zipfile.ZipInfo("report.md") whose external_attr is (stat.S_IFREG | 0o600) << 16.
- _write_output(path: Path, data: bytes, force: bool) -> None: parent directory must exist
  (else OSError "The output directory does not exist."); write via tempfile.mkstemp(prefix
  ".repro-", dir=parent), chmod 0600, write + flush + fsync; with force use os.replace
  (atomic overwrite), otherwise os.link + unlink of the temp file (atomic no-overwrite that
  raises FileExistsError when the target exists); chmod the final path 0600 (OSError
  suppressed); finally unlink the temp file if it still exists.
- _parse_env_keys(value: str) -> list[str]: empty/whitespace -> []; comma-separated
  stripped nonempty keys; every key must fully match ENV_KEY_RE else ValueError
  "Environment variable names must be valid identifiers."; deduplicate preserving order.
- run_command(args: argparse.Namespace) -> int: drop a leading "--" from the command;
  empty command -> stderr "repro: provide a command after `--`." and 2; env-key parse
  errors -> stderr "repro: {error}" and 2; output path = --output or the default
  ("repro-report.zip" for zip format else "repro-report.md"); capture timing with
  time.monotonic around _capture_command; build the report (redact = not --no-redact);
  zip-format output goes through _make_archive else UTF-8 bytes; write via _write_output --
  FileExistsError -> stderr "repro: {output} already exists; choose another path or pass
  --force." and 2; OSError -> stderr "repro: could not write the report to {output}. Check
  the path and permissions." and 2 (deliberately generic, no exception details); then print
  "Report written to {output}" and "Review the report for sensitive information before
  sharing." and return result.result_code.
- inspect_archive(args: argparse.Namespace) -> int: open the ZIP; every member must pass
  _safe_archive_name ("unsafe archive path") and not be a symlink (external_attr >> 16 with
  stat.S_ISLNK -> "symlinks are not allowed"); must contain report.md ("archive does not
  contain report.md"); its declared size and a MAX_ARCHIVE_REPORT_BYTES + 1 read must both
  stay within the limit ("report.md exceeds the inspection size limit"); any OSError/
  BadZipFile/RuntimeError/ValueError -> stderr "repro: cannot inspect this archive. It may
  be invalid, unsafe, or missing report.md." and 2; otherwise write the UTF-8 (replace)
  decoded report to stdout and return 0.
- build_parser() -> argparse.ArgumentParser; main(argv: Sequence[str] | None = None) -> int
  (parse and return int(args.handler(args))); __main__ guard: raise SystemExit(main()).

CLI SURFACE (argparse; prog "repro"; description "Create a redacted Markdown or ZIP report
from a local command run."; epilog documenting the exit codes above)
- Subparsers dest="subcommand", required=True.
- run: -o/--output ("report path (default: repro-report.md/.zip)"); -f/--format choices
  ("markdown", "zip") default "markdown" ("report format (default: markdown)"); -F/--force
  store_true ("allow overwriting the output"); -i/--include-env default "" metavar
  "KEY1,KEY2" ("include only these environment variables (values are still redacted)");
  -n/--no-redact store_true ("disable automatic secret redaction (explicit privacy
  opt-out)"); positional command with nargs=argparse.REMAINDER ("command and arguments;
  place them after `--`"); handler run_command.
- inspect: positional archive ("ZIP archive to inspect"); handler inspect_archive.

EDGE CASES & ERROR HANDLING
- Oversized streams are drained (child never blocks) but truncated with an explicit notice;
  both streams are capped independently.
- Interrupted runs still produce a report, marked interrupted, exit 130.
- Launch failures (127/126) produce a report with a "Launch note" section and the mapped
  exit code.
- Output writing never overwrites silently (atomic link) and never leaks paths in errors.
- Malicious archives (traversal, absolute, drive-like, backslash, symlink members, oversized
  or missing report.md) are rejected by inspect without extraction.
- Empty --include-env collects nothing; invalid env names exit 2 with the exact message.

NON-FUNCTIONAL
- Deterministic report layout; secret redaction applied uniformly to argv, streams, env
  values, git output, and launch errors.
- Bounded memory: 1 MiB per stream, 256 KiB per dependency file, 8 KiB per env value, 10 MiB
  inspection cap.
- Atomic, permission-hardened (0600) writes with fsync; no shell interpolation anywhere
  (Popen with a list, shell=False)."""

from __future__ import annotations
import argparse
import contextlib
from dataclasses import dataclass
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shlex
import stat
import sys
import threading
import time
from typing import BinaryIO, Sequence


# Output is capped independently for stdout and stderr. The child process keeps
# running after the cap is reached; excess bytes are drained but not retained.
OUTPUT_LIMIT_BYTES: int = 1_048_576
DEPENDENCY_FILE_LIMIT_BYTES: int = 262_144
ENV_VALUE_LIMIT_BYTES: int = 8_192
MAX_ARCHIVE_REPORT_BYTES: int = 10 * 1024 * 1024
GIT_TIMEOUT_SECONDS: float = 3.0

DEPENDENCY_FILES: tuple[str, ...] = (
    "pyproject.toml",
    "requirements.txt",
    "requirements-dev.txt",
    "requirements-test.txt",
    "Pipfile",
    "Pipfile.lock",
    "poetry.lock",
    "uv.lock",
    "pdm.lock",
    "setup.cfg",
    "setup.py",
    "tox.ini",
)

ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Redact common assignment forms, bearer credentials, well-known token forms,
# and private-key blocks. This is intentionally heuristic, not a guarantee.
REDACTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"""(?ix)
        (\b(?:api[_-]?key|access[_-]?key|client[_-]?secret|secret|token|
        password|passwd|pwd|credential|private[_-]?key)\b\s*[:=]\s*)
        (["']?)([^\s,;'"<>]+)
        """),
    re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]+"),
    re.compile(r"\b(AKIA)[A-Z0-9]{16}\b"),
    re.compile(r"\b(gh[pousr]_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"(?is)-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----"),
    re.compile(r"(?i)(https?://[^:/\s]+:)[^@/\s]+(@)"),
)
SECRET_OPTION_RE = re.compile(
    r"(?i)(?:api[_-]?key|access[_-]?key|client[_-]?secret|secret|token|"
    r"password|passwd|pwd|credential|private[_-]?key)"
)


@dataclass(frozen=True)
class CapturedStream:
    """A bounded stream capture and the number of bytes discarded."""

    data: bytes
    discarded_bytes: int


@dataclass(frozen=True)
class CommandResult:
    """Outcome of launching and running a command.

    result_code is the CLI-compatible result code documented in this file's
    module docstring. A missing executable maps to 127; other launch failures
    map to 126; signal termination maps to 128 plus the signal number.
    """

    result_code: int
    stdout: CapturedStream
    stderr: CapturedStream
    launch_error: str | None
    interrupted: bool


def redact_text(text: str, enabled: bool = True) -> str:
    """Redact likely secret values in text when redaction is enabled."""
    if not enabled:
        return text

    redacted = text
    for pattern in REDACTION_PATTERNS:
        if pattern.pattern.startswith("(?is)"):
            redacted = pattern.sub("[REDACTED PRIVATE KEY]", redacted)
        elif "https?://" in pattern.pattern:
            redacted = pattern.sub(r"\1[REDACTED]\2", redacted)
        elif "bearer" in pattern.pattern.lower():
            redacted = pattern.sub(r"\1[REDACTED]", redacted)
        elif "AKIA" in pattern.pattern or "gh[pousr]" in pattern.pattern:
            redacted = pattern.sub("[REDACTED TOKEN]", redacted)
        else:
            redacted = pattern.sub(r"\1[REDACTED]", redacted)
    return redacted


def redact_arguments(arguments: Sequence[str], enabled: bool = True) -> list[str]:
    """Redact secret-looking command-line options and their following values."""
    if not enabled:
        return list(arguments)

    output: list[str] = []
    redact_next = False

    for argument in arguments:
        if redact_next:
            output.append("[REDACTED]")
            redact_next = False
            continue

        if argument.startswith("-") and "=" in argument:
            key, _value = argument.split("=", 1)
            if SECRET_OPTION_RE.search(key):
                output.append(f"{key}=[REDACTED]")
                continue

        if argument.startswith("-") and SECRET_OPTION_RE.search(argument):
            output.append(argument)
            redact_next = True
            continue

        output.append(redact_text(argument, enabled=True))

    return output


def _read_capped(stream: BinaryIO, limit: int, storage: bytearray, discarded: list[int]) -> None:
    """Drain a pipe while retaining at most limit bytes."""
    while True:
        chunk = stream.read(64 * 1024)
        if not chunk:
            return

        remaining = max(0, limit - len(storage))
        if remaining:
            storage.extend(chunk[:remaining])
        discarded[0] += max(0, len(chunk) - remaining)


def _capture_command(arguments: Sequence[str]) -> CommandResult:
    """Run argv directly, without a shell, while bounding captured output."""
    import subprocess

    stdout_bytes = bytearray()
    stderr_bytes = bytearray()
    stdout_discarded = [0]
    stderr_discarded = [0]

    try:
        process = subprocess.Popen(
            list(arguments), stdin=None, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False
        )
    except FileNotFoundError:
        return CommandResult(
            127, CapturedStream(b"", 0), CapturedStream(b"", 0), "Command executable was not found.", False
        )
    except PermissionError:
        return CommandResult(
            126,
            CapturedStream(b"", 0),
            CapturedStream(b"", 0),
            "Command could not be started because permission was denied.",
            False,
        )
    except OSError:
        return CommandResult(
            126, CapturedStream(b"", 0), CapturedStream(b"", 0), "Command could not be started.", False
        )

    assert process.stdout is not None
    assert process.stderr is not None

    stdout_thread = threading.Thread(
        target=_read_capped, args=(process.stdout, OUTPUT_LIMIT_BYTES, stdout_bytes, stdout_discarded), daemon=True
    )
    stderr_thread = threading.Thread(
        target=_read_capped, args=(process.stderr, OUTPUT_LIMIT_BYTES, stderr_bytes, stderr_discarded), daemon=True
    )
    stdout_thread.start()
    stderr_thread.start()

    interrupted = False
    try:
        return_code = process.wait()
    except KeyboardInterrupt:
        interrupted = True
        try:
            process.terminate()
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        except OSError:
            process.kill()
            process.wait()
        return_code = 130

    stdout_thread.join()
    stderr_thread.join()

    if interrupted:
        result_code = 130
    elif return_code < 0:
        result_code = 128 + abs(return_code)
    else:
        result_code = return_code

    return CommandResult(
        result_code,
        CapturedStream(bytes(stdout_bytes), stdout_discarded[0]),
        CapturedStream(bytes(stderr_bytes), stderr_discarded[0]),
        None,
        interrupted,
    )


def _decode(data: bytes, redact: bool) -> str:
    """Decode captured bytes without failing on invalid UTF-8."""
    return redact_text(data.decode("utf-8", errors="replace"), enabled=redact)


def _fenced(text: str) -> str:
    """Return a Markdown code fence that cannot be closed by text contents."""
    longest = max((len(match.group(0)) for match in re.finditer(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{text.rstrip()}\n{fence}"


def _stream_section(name: str, captured: CapturedStream, redact: bool) -> str:
    text = _decode(captured.data, redact)
    if captured.discarded_bytes:
        text += (
            f"\n[repro truncated {captured.discarded_bytes} additional bytes; "
            f"the per-stream capture limit is {OUTPUT_LIMIT_BYTES} bytes.]\n"
        )
    return f"## {name}\n\n{_fenced(text)}\n"


def _git_context(cwd: Path) -> str:
    """Collect small, non-secret Git summaries where Git is available."""
    import subprocess

    details: list[str] = []
    commands: tuple[tuple[str, ...], ...] = (("git", "branch", "--show-current"), ("git", "rev-parse", "HEAD"))

    for command in commands:
        try:
            completed = subprocess.run(
                command,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=GIT_TIMEOUT_SECONDS,
                shell=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue

        value = completed.stdout[:4096].decode("utf-8", errors="replace").strip()
        if completed.returncode == 0 and value:
            label = "Branch" if command[1] == "branch" else "Commit"
            details.append(f"- **{label}:** `{redact_text(value)}`")

    try:
        status = subprocess.run(
            ("git", "status", "--porcelain", "--untracked-files=no"),
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=GIT_TIMEOUT_SECONDS,
            shell=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        status = None

    if status is not None and status.returncode == 0:
        dirty = bool(status.stdout.strip())
        details.append(
            "- **Tracked working-tree status:** changes detected"
            if dirty
            else "- **Tracked working-tree status:** clean"
        )
        details.append("- Untracked files are not included in this status.")

    return "\n".join(details) if details else "Unavailable (Git not found or not a repository)."


def _dependency_context(cwd: Path, redact: bool) -> str:
    """Read known dependency files from the current directory with per-file limits."""
    sections: list[str] = []

    for filename in DEPENDENCY_FILES:
        path = cwd / filename
        try:
            if path.is_symlink() or not path.is_file():
                continue
            with path.open("rb") as file:
                data = file.read(DEPENDENCY_FILE_LIMIT_BYTES + 1)
        except OSError:
            continue

        truncated = len(data) > DEPENDENCY_FILE_LIMIT_BYTES
        text = _decode(data[:DEPENDENCY_FILE_LIMIT_BYTES], redact)
        if truncated:
            text += "\n[repro truncated this dependency file at 256 KiB.]\n"
        sections.append(f"### `{filename}`\n\n{_fenced(text)}")

    return "\n\n".join(sections) if sections else "No supported dependency files found."


def _environment_context(keys: Sequence[str], redact: bool) -> str:
    """Include values only for explicitly selected, valid environment keys."""
    if not keys:
        return "Not collected. Use `--include-env KEY1,KEY2` to opt in."

    entries: list[str] = []
    for key in keys:
        value = os.environ.get(key)
        if value is None:
            rendered = "[not set]"
        else:
            encoded = value.encode("utf-8", errors="replace")[:ENV_VALUE_LIMIT_BYTES]
            rendered = _decode(encoded, redact)
            if len(value.encode("utf-8", errors="replace")) > ENV_VALUE_LIMIT_BYTES:
                rendered += " [truncated at 8 KiB]"
        entries.append(f"- `{key}`: {_fenced(rendered)}")

    return "\n".join(entries)


def _build_report(
    arguments: Sequence[str],
    result: CommandResult,
    started_at: datetime,
    elapsed_seconds: float,
    include_env: Sequence[str],
    redact: bool,
) -> str:
    """Build the complete Markdown report."""
    cwd = Path.cwd()
    safe_arguments = redact_arguments(arguments, enabled=redact)
    rendered_argv = json.dumps(safe_arguments, ensure_ascii=False, indent=2)
    rendered_command = shlex.join(safe_arguments)

    sections = [
        "# Local command reproduction report",
        "",
        "> **Review this report before sharing.** It may contain sensitive information.",
        "> `--no-redact` disables automatic redaction; use it only when appropriate.",
        "",
        "## Command",
        "",
        f"Argument list:\n\n{_fenced(rendered_argv)}",
        f"Safely rendered command:\n\n{_fenced(rendered_command)}",
        "",
        "## Run",
        "",
        f"- **Started:** {started_at.isoformat()}",
        f"- **Elapsed:** {elapsed_seconds:.3f} seconds",
        f"- **Result code:** {result.result_code}",
        f"- **Python:** {redact_text(sys.version.split()[0], redact)}",
        f"- **Platform:** {redact_text(platform.platform(), redact)}",
        f"- **Working directory:**\n\n{_fenced(str(cwd))}",
        "",
        "## Git",
        "",
        _git_context(cwd),
        "",
        "## Selected environment variables",
        "",
        _environment_context(include_env, redact),
        "",
        "## Dependency files",
        "",
        _dependency_context(cwd, redact),
        "",
        _stream_section("Standard output", result.stdout, redact),
        _stream_section("Standard error", result.stderr, redact),
    ]

    if result.launch_error:
        sections.extend(["## Launch note", "", redact_text(result.launch_error, redact), ""])
    if result.interrupted:
        sections.extend(["## Interruption", "", "The run was interrupted. The child process was asked to stop.", ""])

    return "\n".join(sections).rstrip() + "\n"


def _safe_archive_name(name: str) -> bool:
    """Reject absolute, traversal, backslash, drive-like, and symlink entries."""
    if not name or "\\" in name:
        return False

    path = PurePosixPath(name)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        return False
    return not (path.parts and ":" in path.parts[0])


def _make_archive(report: str) -> bytes:
    """Create an in-memory ZIP containing only a fixed, safe report path."""
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        info = zipfile.ZipInfo("report.md")
        info.external_attr = (stat.S_IFREG | 0o600) << 16
        archive.writestr(info, report.encode("utf-8"))
    return buffer.getvalue()


def _write_output(path: Path, data: bytes, force: bool) -> None:
    """Write atomically where possible, using owner-only permissions."""
    import tempfile

    parent = path.parent if str(path.parent) else Path()
    if not parent.is_dir():
        msg = "The output directory does not exist."
        raise OSError(msg)

    fd, temporary_name = tempfile.mkstemp(prefix=".repro-", dir=parent)
    temporary_path = Path(temporary_name)

    try:
        os.chmod(temporary_path, 0o600)
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())

        if force:
            os.replace(temporary_path, path)
        else:
            # Linking gives an atomic no-overwrite operation on the same filesystem.
            os.link(temporary_path, path)
            temporary_path.unlink()
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temporary_path.unlink()


def _parse_env_keys(value: str) -> list[str]:
    """Parse and validate a comma-separated environment-variable allowlist."""
    if not value.strip():
        return []
    keys = [item.strip() for item in value.split(",") if item.strip()]
    invalid = [key for key in keys if not ENV_KEY_RE.fullmatch(key)]
    if invalid:
        msg = "Environment variable names must be valid identifiers."
        raise ValueError(msg)
    return list(dict.fromkeys(keys))


def run_command(args: argparse.Namespace) -> int:
    """Run the requested command, write its report, and return its result code."""
    command: list[str] = list(args.command)
    if command and command[0] == "--":
        command.pop(0)
    if not command:
        print("repro: provide a command after `--`.", file=sys.stderr)
        return 2

    try:
        include_env = _parse_env_keys(args.include_env)
    except ValueError as error:
        print(f"repro: {error}", file=sys.stderr)
        return 2

    output = (
        Path(args.output) if args.output else Path("repro-report.zip" if args.format == "zip" else "repro-report.md")
    )
    started_at = datetime.now(timezone.utc)
    start_clock = time.monotonic()
    result = _capture_command(command)
    elapsed = time.monotonic() - start_clock

    report = _build_report(command, result, started_at, elapsed, include_env, redact=not args.no_redact)
    output_data = _make_archive(report) if args.format == "zip" else report.encode("utf-8")

    try:
        _write_output(output, output_data, force=args.force)
    except FileExistsError:
        print(f"repro: {output} already exists; choose another path or pass --force.", file=sys.stderr)
        return 2
    except OSError as error:
        # Do not echo arbitrary exception details that could contain sensitive paths.
        print(f"repro: could not write the report to {output}. Check the path and permissions.", file=sys.stderr)
        return 2

    print(f"Report written to {output}")
    print("Review the report for sensitive information before sharing.")
    return result.result_code


def inspect_archive(args: argparse.Namespace) -> int:
    """Validate a ZIP report and print its report.md without extracting files."""
    import zipfile

    path = Path(args.archive)
    try:
        with zipfile.ZipFile(path, "r") as archive:
            members = archive.infolist()
            for member in members:
                if not _safe_archive_name(member.filename):
                    msg = "unsafe archive path"
                    raise ValueError(msg)
                mode = member.external_attr >> 16
                if stat.S_ISLNK(mode):
                    msg = "symlinks are not allowed"
                    raise ValueError(msg)
            report_info = next((member for member in members if member.filename == "report.md"), None)
            if report_info is None:
                msg = "archive does not contain report.md"
                raise ValueError(msg)
            if report_info.file_size > MAX_ARCHIVE_REPORT_BYTES:
                msg = "report.md exceeds the inspection size limit"
                raise ValueError(msg)
            with archive.open(report_info, "r") as file:
                report_bytes = file.read(MAX_ARCHIVE_REPORT_BYTES + 1)
            if len(report_bytes) > MAX_ARCHIVE_REPORT_BYTES:
                msg = "report.md exceeds the inspection size limit"
                raise ValueError(msg)
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError):
        print("repro: cannot inspect this archive. It may be invalid, unsafe, or missing report.md.", file=sys.stderr)
        return 2

    sys.stdout.write(report_bytes.decode("utf-8", errors="replace"))
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Create the command-line parser and document its supported options."""
    parser = argparse.ArgumentParser(
        prog="repro",
        description="Create a redacted Markdown or ZIP report from a local command run.",
        epilog=(
            "Exit codes: 0 on success; 1–125 preserve the child's code; "
            "126 means the command could not start; 127 means not found; "
            "128+N means signal N; 130 means interrupted; 2 means repro error."
        ),
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    run_parser = subparsers.add_parser("run", help="run a command and create a report")
    run_parser.add_argument("-o", "--output", help="report path (default: repro-report.md/.zip)")
    run_parser.add_argument(
        "-f", "--format", choices=("markdown", "zip"), default="markdown", help="report format (default: markdown)"
    )
    run_parser.add_argument("-F", "--force", action="store_true", help="allow overwriting the output")
    run_parser.add_argument(
        "-i",
        "--include-env",
        default="",
        metavar="KEY1,KEY2",
        help="include only these environment variables (values are still redacted)",
    )
    run_parser.add_argument(
        "-n", "--no-redact", action="store_true", help="disable automatic secret redaction (explicit privacy opt-out)"
    )
    run_parser.add_argument("command", nargs=argparse.REMAINDER, help="command and arguments; place them after `--`")
    run_parser.set_defaults(handler=run_command)

    inspect_parser = subparsers.add_parser("inspect", help="display report.md from a ZIP")
    inspect_parser.add_argument("archive", help="ZIP archive to inspect")
    inspect_parser.set_defaults(handler=inspect_archive)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments and return the documented CLI result code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
