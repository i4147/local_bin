#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: cmdstats.py, a CLI that counts the first command token in
Bash and/or Zsh history files and writes the totals to a CSV.

PURPOSE & SCOPE
- Single-file Termux/Linux CLI (first line is the env-python shebang pointing at
  /data/data/com.termux/files/usr/bin/env). Reads one or more history files, extracts the
  leading command word of every history entry, aggregates counts, and writes a two-column
  CSV (cmd, invocations).
- Default behavior rebuilds the CSV from the selected history files; -u/--update instead
  adds this run's counts onto the counts already stored in the existing CSV.

SHARED GLOB HELPER
- _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
  drop-in replacement for Path.glob()/Path.rglob() that walks the tree with os.scandir
  (entries classified from directory data, no extra stat() calls); pathlib pattern
  semantics: *, ?, [...] and whole-component ** wildcards; dotfiles are matched; **
  never descends into symlinked directories; recursive=True prepends a ** component
  (rglob behavior); raises NotImplementedError if the pattern starts with "/", ValueError
  for an empty non-recursive pattern or for ** embedded in a larger component; ".." parts
  are traversed literally, never pattern-matched; yields nothing when root is not a
  directory; de-duplicates (keeping first occurrence) when two ** components occur.

PUBLIC INTERFACE
- ZSH_EXTENDED_HISTORY_PREFIX = re.compile(r"^: \d+:\d+;") -- strips one leading Zsh
  extended-history timestamp prefix of the form ": <int>:<int>;".
- HISTORY_GLOBS = ("*bash_history", "*zsh_history") -- filename patterns used when a
  positional path is a directory.
- parse_args() -> argparse.Namespace: argparse(description="Count the first command token
  in shell history files.") with:
  - --history-file: action="append", type=Path, metavar="PATH", help "History file to
    read. May be repeated. Defaults to ~/.bash_history and ~/.zsh_history."
  - paths: nargs="*", metavar="PATH", help "History file or directory to read;
    directories are searched recursively for history files. Overrides --history-file.
    When no path is given, the defaults above apply."
  - -o/--output: type=Path, default=Path("cmdstats.csv"), metavar="PATH", help "CSV
    output path (default: ./cmdstats.csv)."
  - -u/--update: store_true, help "Add this run's counts to counts already in the
    output CSV."
  - -t/--top: type=int, metavar="N", help "Write only the N most-used commands."
  - -m/--min-count: type=int, default=1, metavar="N", help "Omit commands used fewer
    than N times (default: 1)."
  - -s/--sort: choices=("count", "name"), default="count", help "Sort by usage count or
    command name (default: count)."
  - -a/--ascending: store_true, help "Sort counts from lowest to highest; applies with
    --sort count."
  - -q/--quiet: store_true, help "Suppress the completion message."
- history_paths(requested: Sequence[Path] | None, paths: Sequence[str] = ()) ->
  list[Path]: when positional *paths* are given they win: each is mapped to Path; a
  directory yields sorted files matching any HISTORY_GLOBS pattern via
  _scandir_glob(p, pattern, recursive=True) filtered to is_file(); a plain file yields
  itself; a missing path prints "Warning: path not found; skipping: {p}" to stderr and is
  skipped; results are de-duplicated by resolved path keeping first-seen order. Otherwise
  *requested* (the --history-file list) is returned as-is; with neither, return
  [Path.home() / ".bash_history", Path.home() / ".zsh_history"].
- command_from_history_line(line: str) -> str | None: strip, remove one Zsh
  extended-history prefix via ZSH_EXTENDED_HISTORY_PREFIX.sub("", ..., count=1), strip
  again; return None for empty lines or lines starting with "#"; split with
  shlex.split(line, comments=False) and return None on ValueError (unmatched quotes);
  return the first token, or None when no tokens remain.
- count_commands(paths: Sequence[Path]) -> Counter[str]: for each path, warn to stderr
  "Warning: history file not found; skipping: {path}" when it is not a file; otherwise
  open with encoding="utf-8", errors="replace" and count command_from_history_line
  results; on OSError print "Warning: could not read {path}: {error}" to stderr.
- merge_existing_csv(output: Path, new_counts: Counter[str]) -> Counter[str]: start from
  Counter(new_counts); when output exists, read it with csv.DictReader (newline="",
  utf-8); if fieldnames lack "cmd" or "invocations", warn to stderr "Warning: {output}
  does not have the expected 'cmd' and 'invocations' columns; replacing it." and return
  the new counts; for each row with a truthy cmd and invocations, add int(invocations)
  to that command (only when positive), skipping rows whose count is not a valid int
  with "Warning: ignoring invalid count for {command!r} in {output}." on stderr; on
  OSError print "Warning: could not read existing {output}: {error}; writing counts from
  this run only." to stderr.
- make_rows(counts: Counter[str], sort_by: str, ascending: bool, min_count: int, top:
  int | None) -> list[tuple[str, int]]: keep entries with count >= min_count; when
  sort_by == "name" sort by command name casefolded (ascending flag has no effect);
  otherwise sort by (count, casefolded name) with reverse=not ascending (so the default
  is highest count first and ties break on casefolded name, reversed together); finally
  truncate to the first *top* rows when top is not None.
- write_csv(output: Path, rows: Sequence[tuple[str, int]]) -> None: mkdir parents of the
  output, write with csv.writer (mode "w", newline="", encoding="utf-8") a header row
  ["cmd", "invocations"] followed by the rows; on OSError raise
  SystemExit(f"Error: could not write {output}: {error}") from the original error.
- main() -> None: parse args; raise SystemExit("Error: --top must be zero or greater.")
  when --top is negative and SystemExit("Error: --min-count must be at least 1.") when
  --min-count < 1; count commands over history_paths(args.history_file, args.paths);
  when --update, merge the existing CSV counts in; build rows via make_rows; write_csv;
  unless --quiet, print f"{action} {len(rows)} commands to {args.output}" with action
  "Updated" under --update else "Wrote".

ENTRY POINT
- Standard guard: if __name__ == "__main__": raise SystemExit(main()); main returning
  None yields exit code 0.

EDGE CASES & ERROR HANDLING
- Comment lines and blank history entries produce no count; malformed lines (unmatched
  quotes) are silently skipped.
- History files are read with errors="replace" so broken UTF-8 never crashes a run.
- A negative --top or --min-count below 1 exits with the exact error message above.
- --top 0 writes a header-only CSV; --sort name ignores --ascending (name order is
  always A-Z by casefold).
- Missing files and unreadable CSVs are warnings on stderr, never fatal; only CSV write
  failures terminate via SystemExit.

NON-FUNCTIONAL
- Stdlib only (argparse, csv, re, shlex, collections.Counter, pathlib); no third-party
  imports; deterministic output ordering per the sort rules; the CSV is rewritten in
  place (no atomic write)."""

from __future__ import annotations
import argparse
from collections import Counter
import csv
from fnmatch import translate
import os
from pathlib import Path
import re
import shlex
import sys
from typing import TYPE_CHECKING, Sequence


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


ZSH_EXTENDED_HISTORY_PREFIX = re.compile(r"^: \d+:\d+;")

HISTORY_GLOBS = ("*bash_history", "*zsh_history")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Count the first command token in shell history files.")
    parser.add_argument(
        "--history-file",
        action="append",
        type=Path,
        metavar="PATH",
        help=("History file to read. May be repeated. Defaults to ~/.bash_history and ~/.zsh_history."),
    )
    parser.add_argument(
        "paths",
        nargs="*",
        metavar="PATH",
        help=(
            "History file or directory to read; directories are searched recursively for history files. "
            "Overrides --history-file. When no path is given, the defaults above apply."
        ),
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("cmdstats.csv"),
        metavar="PATH",
        help="CSV output path (default: ./cmdstats.csv).",
    )
    parser.add_argument(
        "-u", "--update", action="store_true", help="Add this run's counts to counts already in the output CSV."
    )
    parser.add_argument("-t", "--top", type=int, metavar="N", help="Write only the N most-used commands.")
    parser.add_argument(
        "-m",
        "--min-count",
        type=int,
        default=1,
        metavar="N",
        help="Omit commands used fewer than N times (default: 1).",
    )
    parser.add_argument(
        "-s",
        "--sort",
        choices=("count", "name"),
        default="count",
        help="Sort by usage count or command name (default: count).",
    )
    parser.add_argument(
        "-a", "--ascending", action="store_true", help="Sort counts from lowest to highest; applies with --sort count."
    )
    parser.add_argument("-q", "--quiet", action="store_true", help="Suppress the completion message.")
    return parser.parse_args()


def history_paths(requested: Sequence[Path] | None, paths: Sequence[str] = ()) -> list[Path]:
    if paths:
        out: list[Path] = []
        seen: set[Path] = set()
        for p in map(Path, paths):
            if p.is_dir():
                cands = sorted(
                    f for pattern in HISTORY_GLOBS for f in _scandir_glob(p, pattern, recursive=True) if f.is_file()
                )
            elif p.is_file():
                cands = [p]
            else:
                print(f"Warning: path not found; skipping: {p}", file=sys.stderr)
                continue
            for f in cands:
                key = f.resolve()
                if key not in seen:
                    seen.add(key)
                    out.append(f)
        return out

    if requested:
        return list(requested)

    return [Path.home() / ".bash_history", Path.home() / ".zsh_history"]


def command_from_history_line(line: str) -> str | None:
    """Return the first token, stripping Zsh extended-history timestamps."""
    line = ZSH_EXTENDED_HISTORY_PREFIX.sub("", line.strip(), count=1).strip()

    if not line or line.startswith("#"):
        return None

    try:
        tokens = shlex.split(line, comments=False)
    except ValueError:
        # Ignore malformed or incomplete entries, such as unmatched quotes.
        return None

    return tokens[0] if tokens else None


def count_commands(paths: Sequence[Path]) -> Counter[str]:
    counts: Counter[str] = Counter()

    for path in paths:
        if not path.is_file():
            print(f"Warning: history file not found; skipping: {path}", file=sys.stderr)
            continue

        try:
            with path.open("r", encoding="utf-8", errors="replace") as history_file:
                for line in history_file:
                    command = command_from_history_line(line)
                    if command is not None:
                        counts[command] += 1
        except OSError as error:
            print(f"Warning: could not read {path}: {error}", file=sys.stderr)

    return counts


def merge_existing_csv(output: Path, new_counts: Counter[str]) -> Counter[str]:
    """Add counts from an existing CSV to the counts collected this run."""
    combined = Counter(new_counts)

    if not output.is_file():
        return combined

    try:
        with output.open("r", newline="", encoding="utf-8") as csv_file:
            reader = csv.DictReader(csv_file)

            if not reader.fieldnames or not {"cmd", "invocations"}.issubset(reader.fieldnames):
                print(
                    f"Warning: {output} does not have the expected 'cmd' and 'invocations' columns; replacing it.",
                    file=sys.stderr,
                )
                return combined

            for row in reader:
                command = row.get("cmd")
                invocations = row.get("invocations")

                if not command or not invocations:
                    continue

                try:
                    count = int(invocations)
                except ValueError:
                    print(f"Warning: ignoring invalid count for {command!r} in {output}.", file=sys.stderr)
                    continue

                if count > 0:
                    combined[command] += count

    except OSError as error:
        print(
            f"Warning: could not read existing {output}: {error}; writing counts from this run only.", file=sys.stderr
        )

    return combined


def make_rows(
    counts: Counter[str], sort_by: str, ascending: bool, min_count: int, top: int | None
) -> list[tuple[str, int]]:
    rows = [(command, count) for command, count in counts.items() if count >= min_count]

    if sort_by == "name":
        rows.sort(key=lambda row: row[0].casefold())
    else:
        rows.sort(key=lambda row: (row[1], row[0].casefold()), reverse=not ascending)

    if top is not None:
        rows = rows[:top]

    return rows


def write_csv(output: Path, rows: Sequence[tuple[str, int]]) -> None:
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("w", newline="", encoding="utf-8") as csv_file:
            writer = csv.writer(csv_file)
            writer.writerow(["cmd", "invocations"])
            writer.writerows(rows)
    except OSError as error:
        msg = f"Error: could not write {output}: {error}"
        raise SystemExit(msg) from error


def main() -> None:
    args = parse_args()

    if args.top is not None and args.top < 0:
        msg = "Error: --top must be zero or greater."
        raise SystemExit(msg)
    if args.min_count < 1:
        msg = "Error: --min-count must be at least 1."
        raise SystemExit(msg)

    counts = count_commands(history_paths(args.history_file, args.paths))

    # Combine Bash and Zsh history counts first, then optionally merge them
    # into the existing CSV. Filters and sorting apply to the final totals.
    if args.update:
        counts = merge_existing_csv(args.output, counts)

    rows = make_rows(counts=counts, sort_by=args.sort, ascending=args.ascending, min_count=args.min_count, top=args.top)
    write_csv(args.output, rows)

    if not args.quiet:
        action = "Updated" if args.update else "Wrote"
        print(f"{action} {len(rows)} commands to {args.output}")


if __name__ == "__main__":
    raise SystemExit(main())
