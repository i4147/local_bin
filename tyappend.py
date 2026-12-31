#!/data/data/com.termux/files/usr/bin/env python
r"""PROMPT: tyappend.py, a CLI (argparse prog
"annotate_ty.py") that runs 'ty check' over the given paths, parses its
diagnostics, appends each as an idempotent end-of-line '# ty[...]' comment,
previews a colored unified diff by default, and writes files in place only
with -w.

PURPOSE & SCOPE
- Single-file type-check annotation tool (Linux/Termux, Python 3.11+);
  drives the external 'ty' executable; otherwise stdlib only.

FUNCTIONAL REQUIREMENTS
- CLI: prog "annotate_ty.py"; description "Run `ty check` and append its
  diagnostics as end-of-line comments."; RawDescriptionHelpFormatter;
  epilog EPILOG = "examples:" plus five '%(prog)s' usage lines (bare; '
  -w'; ' -w src tests -j 8'; ' -w --ty-arg=--python-version=3.12 src'; '
  --no-color utils.py') with aligned '# ...' comments.
- Arguments: 'paths' nargs='*' metavar PATH help "files or directories to
  check and annotate (default: '.')"; '-w/--write' store_true help "modify
  files in place (default: show colored diff only)"; '-j/--jobs' type=int
  default os.cpu_count() or 1 help "parallel workers (default: CPU count)";
  '--ty-arg' action append default [] metavar ARG help "extra argument
  passed to `ty check`; repeatable, use the = form, e.g.
  --ty-arg=--python-version=3.12"; '--no-color' store_true help "disable
  ANSI colors".
- Execution: check_paths = args.paths or ['.']; run ["ty", "check",
  *ty_args, *check_paths] (capture_output, text, utf-8, errors=replace,
  check=False); missing binary -> exit "error: 'ty' executable not found
  on PATH"; returncode not in (0, 1) -> exit "error: ty exited with {rc}:
  {stderr.strip()}"; return stdout + "\n" + stderr.
- Parsing: each line matching DIAG_RE yields note "ty[{code or sev}]:
  {msg.strip()}" grouped per resolved absolute path (relative to cwd) and
  1-based line, deduplicated.
- Annotate only diagnostics whose file exists at or below a resolved check
  root (path == root or root in path.parents); none -> stderr "no
  diagnostics to annotate", exit 0.
- Annotation: out-of-range line -> warning "line {n}: out of range,
  skipped"; line ending with backslash -> warning "line {n}: backslash
  continuation, skipped"; notes whose "# {note}" already occurs in the
  line are dropped (idempotent); the rest append as "  # {n1}; {n2}" after
  rstripped trailing whitespace, preserving the line ending.
- Worker: read bytes, decode UTF-8 (keeps CRLF); read error -> warning
  "read failed: {exc}"; with -w write via same-dir temp "{name}.tmp" +
  os.replace, warning "write failed: {exc}" on OSError (temp unlinked);
  produce a difflib unified diff (fromfile "a/{relpath}", tofile
  "b/{relpath}", relpath vs cwd) whenever content changed.
- Output: warnings to stderr "warning: {label}: {w}"; changed diffs printed
  line by line, colorized when stdout is a tty and not --no-color (BOLD
  +++/---, CYAN @@, GREEN +, RED -); final stderr line "\n{changed}
  file(s) {updated if -w else would update}."; exit 0.

PUBLIC INTERFACE
- DIAG_RE: compiled ^(?P<path>.+?):(?P<line>\d+):(?P<col>\d+):\s+
  (?P<sev>error|warning|info)(?:\[(?P<code>[^\]]+)\])?\s+(?P<msg>.+)$
- RESET/BOLD/GREEN/RED/CYAN = \x1b[0m, \x1b[1m, \x1b[32m, \x1b[31m,
  \x1b[36m; Diags = dict[int, list[str]]; EPILOG: str.
- run_ty(paths: list[str], extra: list[str]) -> str.
- parse_diagnostics(text: str, base: Path) -> dict[Path, Diags].
- annotate(source: str, diags: Diags) -> tuple[str, list[str]].
- process(job: tuple[Path, str, Diags, bool]) -> tuple[str, str,
  list[str]]: (label, diff, warnings); job is (path, label, diags, write).
- colorize(diff: str) -> list[str].
- main(argv: list[str] | None = None) -> int; guard raises
  SystemExit(main()).

ARCHITECTURE & ALGORITHMS
- ProcessPoolExecutor, workers = max(1, args.jobs), pool.map(process,
  jobs, chunksize=max(1, len(jobs) // (workers * 4))); results consumed in
  submission order.
- Stdlib: argparse, difflib, os, re, subprocess, sys, pathlib,
  concurrent.futures.

EDGE CASES & ERROR HANDLING
- Missing 'ty' or fatal ty exit (not 0/1): hard exit, no edits; per-file
  read/write failures become warnings and the run continues.
- Out-of-range lines and backslash continuations skipped with warnings;
  re-running on annotated files changes nothing.

NON-FUNCTIONAL
- Deterministic output order (pool.map); colors auto-disabled off-tty or
  with --no-color; in-place writes atomic (temp + os.replace) only -w.
- Shebang '#!/data/data/com.termux/files/usr/bin/env python'."""

from __future__ import annotations
import argparse
from concurrent.futures import ProcessPoolExecutor
import difflib
import os
from pathlib import Path
import re
import subprocess
import sys


DIAG_RE = re.compile(
    r"^(?P<path>.+?):(?P<line>\d+):(?P<col>\d+):\s+"
    r"(?P<sev>error|warning|info)(?:\[(?P<code>[^\]]+)\])?\s+(?P<msg>.+)$"
)
RESET = "\033[0m"
BOLD = "\033[1m"
GREEN = "\033[32m"
RED = "\033[31m"
CYAN = "\033[36m"

Diags = dict[int, list[str]]

EPILOG = """\
examples:
  %(prog)s                                 # check '.', preview colored diff
  %(prog)s -w                              # check '.', annotate in place
  %(prog)s -w src tests -j 8               # only check/annotate src and tests
  %(prog)s -w --ty-arg=--python-version=3.12 src
  %(prog)s --no-color utils.py             # single file, plain diff
"""


def run_ty(paths: list[str], extra: list[str]) -> str:
    """Run `ty check` and return its combined output."""
    cmd = ["ty", "check", *extra, *paths]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,  # ty exits 1 when diagnostics exist; that is not a failure
        )
    except FileNotFoundError:
        sys.exit("error: 'ty' executable not found on PATH")
    if proc.returncode not in (0, 1):
        sys.exit(f"error: ty exited with {proc.returncode}: {proc.stderr.strip()}")
    return f"{proc.stdout}\n{proc.stderr}"


def parse_diagnostics(text: str, base: Path) -> dict[Path, Diags]:
    """Group ty diagnostics by absolute file path and line number."""
    out: dict[Path, Diags] = {}
    for line in text.splitlines():
        m = DIAG_RE.match(line.strip())
        if not m:
            continue
        path = (base / m["path"]).resolve()
        note = f"ty[{m['code'] or m['sev']}]: {m['msg'].strip()}"
        notes = out.setdefault(path, {}).setdefault(int(m["line"]), [])
        if note not in notes:
            notes.append(note)
    return out


def annotate(source: str, diags: Diags) -> tuple[str, list[str]]:
    """Return source with comments appended to flagged lines."""
    lines = source.splitlines(keepends=True)
    warnings: list[str] = []
    for lineno, notes in diags.items():
        idx = lineno - 1
        if not 0 <= idx < len(lines):
            warnings.append(f"line {lineno}: out of range, skipped")
            continue
        raw = lines[idx]
        body = raw.rstrip("\r\n")
        eol = raw[len(body) :]
        if body.endswith("\\"):
            warnings.append(f"line {lineno}: backslash continuation, skipped")
            continue
        fresh = [n for n in notes if f"# {n}" not in body]  # idempotent
        if not fresh:
            continue
        lines[idx] = f"{body.rstrip()}  # {'; '.join(fresh)}{eol}"
    return "".join(lines), warnings


def process(job: tuple[Path, str, Diags, bool]) -> tuple[str, str, list[str]]:
    """Worker: annotate one file, optionally write it atomically, return diff."""
    path, label, diags, write = job
    try:
        original = path.read_bytes().decode("utf-8")  # keeps CRLF intact
    except (OSError, UnicodeDecodeError) as exc:
        return label, "", [f"read failed: {exc}"]

    updated, warns = annotate(original, diags)
    if updated == original:
        return label, "", warns

    if write:
        tmp = path.with_name(path.name + ".tmp")
        try:
            tmp.write_bytes(updated.encode("utf-8"))
            os.replace(tmp, path)  # atomic rename
        except OSError as exc:
            tmp.unlink(missing_ok=True)
            warns.append(f"write failed: {exc}")
            return label, "", warns

    diff = "".join(
        difflib.unified_diff(
            original.splitlines(keepends=True),
            updated.splitlines(keepends=True),
            fromfile=f"a/{label}",
            tofile=f"b/{label}",
        )
    )
    return label, diff, warns


def colorize(diff: str) -> list[str]:
    out = []
    for ln in diff.splitlines():
        if ln.startswith(("+++", "---")):
            out.append(f"{BOLD}{ln}{RESET}")
        elif ln.startswith("@@"):
            out.append(f"{CYAN}{ln}{RESET}")
        elif ln.startswith("+"):
            out.append(f"{GREEN}{ln}{RESET}")
        elif ln.startswith("-"):
            out.append(f"{RED}{ln}{RESET}")
        else:
            out.append(ln)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="annotate_ty.py",
        description="Run `ty check` and append its diagnostics as end-of-line comments.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument(
        "paths", nargs="*", metavar="PATH", help="files or directories to check and annotate (default: '.')"
    )
    ap.add_argument(
        "-w", "--write", action="store_true", help="modify files in place (default: show colored diff only)"
    )
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 1, help="parallel workers (default: CPU count)")
    ap.add_argument(
        "--ty-arg",
        action="append",
        default=[],
        metavar="ARG",
        help="extra argument passed to `ty check`; repeatable, use the = form, e.g. --ty-arg=--python-version=3.12",
    )
    ap.add_argument("--no-color", action="store_true", help="disable ANSI colors")
    args = ap.parse_args(argv)

    base = Path.cwd()
    check_paths = args.paths or ["."]
    output = run_ty(check_paths, args.ty_arg)
    diags_all = parse_diagnostics(output, base)
    roots = [Path(p).resolve() for p in check_paths]

    targets = [
        (path, diags)
        for path, diags in diags_all.items()
        if path.is_file() and any(path == r or r in path.parents for r in roots)
    ]
    if not targets:
        print("no diagnostics to annotate", file=sys.stderr)
        return 0

    jobs = [(p, os.path.relpath(p, base), d, args.write) for p, d in targets]
    workers = max(1, args.jobs)
    chunk = max(1, len(jobs) // (workers * 4))
    use_color = not args.no_color and sys.stdout.isatty()

    changed = 0
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for label, diff, warns in pool.map(process, jobs, chunksize=chunk):
            for w in warns:
                print(f"warning: {label}: {w}", file=sys.stderr)
            if diff:
                changed += 1
                for ln in colorize(diff) if use_color else diff.splitlines():
                    print(ln)

    action = "updated" if args.write else "would update"
    print(f"\n{changed} file(s) {action}.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
