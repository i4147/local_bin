#!/data/data/com.termux/files/usr/bin/env python
import argparse
import shutil
import subprocess
import sys
from pathlib import Path

MARKER = "# ===== ruff report (auto-generated) ====="
RUFF_ARGS = ["check", "--diff", "--fix", "--unsafe-fixes"]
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


def run_ruff(ruff: str, path: Path) -> str:
    """Run ruff on a single file and return its combined output."""
    result = subprocess.run(
        [ruff, *RUFF_ARGS, str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,  # ruff exits non-zero when issues remain; that is expected
    )
    return (result.stdout + result.stderr).rstrip("\n")


def process_file(ruff: str, path: Path) -> bool:
    """Update the file's ruff report. Return True only if the file was written."""
    original = path.read_text(encoding="utf-8")
    lines = original.splitlines()
    report = run_ruff(ruff, path)

    has_old_report = MARKER in lines
    body = strip_previous_report(lines)
    while body and not body[-1].strip():
        body.pop()

    if report:
        commented = [f"# {line}".rstrip() for line in report.splitlines()]
        new_text = "\n".join([*body, "", MARKER, *commented]) + "\n"
    elif has_old_report:
        # No issues now, but a stale report exists from a previous run: remove it.
        new_text = "\n".join(body) + "\n" if body else ""
    else:
        # No issues and no previous report: append nothing and leave the file untouched.
        return False

    if new_text == original:
        return False

    path.write_text(new_text, encoding="utf-8")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Append ruff check --diff output to .py files as comments.",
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

    ruff = shutil.which("ruff")
    if ruff is None:
        sys.exit("error: ruff not found in PATH (install with: pip install ruff)")

    files = collect_files(args.paths, Path(__file__).resolve())
    if not files:
        print("No .py files found.")
        return 0

    failures = 0
    for path in files:
        try:
            changed = process_file(ruff, path)
        except (OSError, UnicodeDecodeError) as exc:
            failures += 1
            print(f"skip {path}: {exc}", file=sys.stderr)
            continue
        print(f"updated {path}" if changed else f"unchanged {path}")

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
