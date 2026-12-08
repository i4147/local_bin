#!/data/data/com.termux/files/usr/bin/env python

"""Create a redacted, shareable Markdown or ZIP report from a local command.

Exit codes:
  0          The command succeeded.
  1–125      The command's exit code, unchanged.
  126        The command could not be started (for example, permission denied).
  127        The command executable was not found.
  128+N      The command was terminated by signal N.
  130        The run was interrupted with Ctrl-C.
  2          repro encountered invalid arguments or an output/inspection error.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import platform
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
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
            key, value = argument.split("=", 1)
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
    stdout_bytes = bytearray()
    stderr_bytes = bytearray()
    stdout_discarded = [0]
    stderr_discarded = [0]

    try:
        process = subprocess.Popen(
            list(arguments),
            stdin=None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
        )
    except FileNotFoundError:
        return CommandResult(
            127,
            CapturedStream(b"", 0),
            CapturedStream(b"", 0),
            "Command executable was not found.",
            False,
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
            126,
            CapturedStream(b"", 0),
            CapturedStream(b"", 0),
            "Command could not be started.",
            False,
        )

    assert process.stdout is not None
    assert process.stderr is not None

    stdout_thread = threading.Thread(
        target=_read_capped,
        args=(process.stdout, OUTPUT_LIMIT_BYTES, stdout_bytes, stdout_discarded),
        daemon=True,
    )
    stderr_thread = threading.Thread(
        target=_read_capped,
        args=(process.stderr, OUTPUT_LIMIT_BYTES, stderr_bytes, stderr_discarded),
        daemon=True,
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
    details: list[str] = []
    commands: tuple[tuple[str, ...], ...] = (
        ("git", "branch", "--show-current"),
        ("git", "rev-parse", "HEAD"),
    )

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
        sections.extend([
            "## Launch note",
            "",
            redact_text(result.launch_error, redact),
            "",
        ])
    if result.interrupted:
        sections.extend([
            "## Interruption",
            "",
            "The run was interrupted. The child process was asked to stop.",
            "",
        ])

    return "\n".join(sections).rstrip() + "\n"


def _safe_archive_name(name: str) -> bool:
    """Reject absolute, traversal, backslash, drive-like, and symlink entries."""
    if not name or "\\" in name:
        return False

    path = PurePosixPath(name)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        return False
    if path.parts and ":" in path.parts[0]:
        return False
    return True


def _make_archive(report: str) -> bytes:
    """Create an in-memory ZIP containing only a fixed, safe report path."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        info = zipfile.ZipInfo("report.md")
        info.external_attr = (stat.S_IFREG | 0o600) << 16
        archive.writestr(info, report.encode("utf-8"))
    return buffer.getvalue()


def _write_output(path: Path, data: bytes, force: bool) -> None:
    """Write atomically where possible, using owner-only permissions."""
    parent = path.parent if str(path.parent) else Path(".")
    if not parent.is_dir():
        raise OSError("The output directory does not exist.")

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
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    finally:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass


def _parse_env_keys(value: str) -> list[str]:
    """Parse and validate a comma-separated environment-variable allowlist."""
    if not value.strip():
        return []
    keys = [item.strip() for item in value.split(",") if item.strip()]
    invalid = [key for key in keys if not ENV_KEY_RE.fullmatch(key)]
    if invalid:
        raise ValueError("Environment variable names must be valid identifiers.")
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

    report = _build_report(
        command,
        result,
        started_at,
        elapsed,
        include_env,
        redact=not args.no_redact,
    )
    output_data = _make_archive(report) if args.format == "zip" else report.encode("utf-8")

    try:
        _write_output(output, output_data, force=args.force)
    except FileExistsError:
        print(
            f"repro: {output} already exists; choose another path or pass --force.",
            file=sys.stderr,
        )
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
    path = Path(args.archive)
    try:
        with zipfile.ZipFile(path, "r") as archive:
            members = archive.infolist()
            for member in members:
                if not _safe_archive_name(member.filename):
                    raise ValueError("unsafe archive path")
                mode = member.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise ValueError("symlinks are not allowed")
            report_info = next(
                (member for member in members if member.filename == "report.md"),
                None,
            )
            if report_info is None:
                raise ValueError("archive does not contain report.md")
            if report_info.file_size > MAX_ARCHIVE_REPORT_BYTES:
                raise ValueError("report.md exceeds the inspection size limit")
            with archive.open(report_info, "r") as file:
                report_bytes = file.read(MAX_ARCHIVE_REPORT_BYTES + 1)
            if len(report_bytes) > MAX_ARCHIVE_REPORT_BYTES:
                raise ValueError("report.md exceeds the inspection size limit")
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError):
        print(
            "repro: cannot inspect this archive. It may be invalid, unsafe, or missing report.md.",
            file=sys.stderr,
        )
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
        "-f",
        "--format",
        choices=("markdown", "zip"),
        default="markdown",
        help="report format (default: markdown)",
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
        "-n",
        "--no-redact",
        action="store_true",
        help="disable automatic secret redaction (explicit privacy opt-out)",
    )
    run_parser.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="command and arguments; place them after `--`",
    )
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
