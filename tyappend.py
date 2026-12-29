#!/data/data/com.termux/files/usr/bin/env python
"""Run `ty check` on .py files and append the diagnostics to each file
as comments. Accepts files and/or directories (searched recursively)."""

import argparse
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

MARKER = "# ===== ty check report (auto-generated) ====="
TY_ARGS = ["check", "--output-format", "concise"]
# Matches the leading "path:line:col:" of a concise diagnostic line.
DIAG_RE = re.compile(r"^(.+?):(\d+):(\d+):\s")
SKIP_DIRS = {"__pycache__", "venv", "env", "site-packages", "node_modules"}


def strip_previous_report(lines: list[str]) -> list[str]:
    """Drop an earlier report block so re-runs do not accumulate."""
    for i, line in enumerate(lines):
        if line == MARKER:
            return lines[:i]
    return lines


def is_skipped(path: Path, root: Path) -> bool:
    """True if any directory between root and path is hidden or excluded."""
    parts = path.relative_to(root).parts[:-1]
    return any(part.startswith(".") or part in SKIP_DIRS for part in parts)


def collect_files(inputs: list[str], self_path: Path) -> list[Path]:
    """Expand the given files and directories into a sorted list of .py files."""
    found: set[Path] = set()
    for item in inputs:
        target = Path(item).resolve()
        if not target.exists():
            print(f"skip {item}: no such file or directory", file=sys.stderr)
        elif target == self_path:
            print(f"skip {item}: this script is excluded from processing", file=sys.stderr)
        elif target.is_file():
            if target.suffix == ".py":
                found.add(target)
            else:
                print(f"skip {item}: not a .py file", file=sys.stderr)
        elif target.is_dir():
            for path in target.rglob("*.py"):
                if path.is_file() and path.resolve() != self_path and not is_skipped(path, target):
                    found.add(path.resolve())
    return sorted(found)


def run_ty(ty: str, files: list[Path]) -> dict[Path, list[str]]:
    """Run ty once over all files and group diagnostic lines by file."""
    cwd = Path.cwd()
    result = subprocess.run(
        [ty, *TY_ARGS, *(str(f) for f in files)],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,  # ty exits non-zero when diagnostics exist; that is expected
    )
    grouped: dict[Path, list[str]] = defaultdict(list)
    for line in result.stdout.splitlines():
        match = DIAG_RE.match(line)
        if not match:
            continue  # skip summary lines such as "Found 3 diagnostics"
        reported = Path(match.group(1))
        if not reported.is_absolute():
            reported = cwd / reported
        grouped[reported.resolve()].append(line)
    return grouped


def process_file(path: Path, diagnostics: list[str]) -> bool:
    """Write the ty report to path. Return True only if the file was rewritten."""
    original = path.read_text(encoding="utf-8")
    lines = original.splitlines()
    body = strip_previous_report(lines)
    has_old_report = len(body) != len(lines)

    if not diagnostics and not has_old_report:
        return False  # clean file with no prior report: leave it untouched

    while body and not body[-1].strip():
        body.pop()

    if diagnostics:
        new_lines = [*body, "", MARKER, *(f"# {line}".rstrip() for line in diagnostics)]
    else:
        new_lines = body  # clean file: only remove the stale report

    new_text = "\n".join(new_lines) + "\n"
    if new_text == original:
        return False  # avoid touching the file when the content is identical
    path.write_text(new_text, encoding="utf-8")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Append ty check diagnostics to .py files as comments.",
        epilog=(
            "examples:\n"
            "  %(prog)s                       # recurse through the current directory\n"
            "  %(prog)s src                   # recurse through ./src\n"
            "  %(prog)s main.py utils/ tests  # mix of files and directories\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("paths", nargs="*", default=["."], help="files or directories to check (default: .)")
    args = parser.parse_args()

    ty = shutil.which("ty")
    if ty is None:
        sys.exit("error: ty not found in PATH (install with: pip install ty)")

    files = collect_files(args.paths, Path(__file__).resolve())
    if not files:
        print("No .py files found.")
        return 0

    grouped = run_ty(ty, files)

    failures = 0
    for path in files:
        try:
            changed = process_file(path, grouped.get(path, []))
        except (OSError, UnicodeDecodeError) as exc:
            failures += 1
            print(f"skip {path}: {exc}", file=sys.stderr)
            continue
        if changed:
            print(f"updated {path}")

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
