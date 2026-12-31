#!/data/data/com.termux/files/usr/bin/env python

r"""PROMPT: json_merger.py, a CLI that merges the largest compatible
group of JSON files (schema-matched, including all-string "bilingual" dictionaries) into one
output file with configurable conflict handling.

PURPOSE & SCOPE
- Collect input JSON files from files, directories, or glob patterns; classify each parsed
  document by a structural schema tuple; pick the LARGEST group of files sharing one
  schema; deep-merge them in input order; optionally deduplicate list items and sort keys;
  write the merged document to an exact path (-O, never overwriting) or a randomly named
  new file in a directory (-o).
- Dependencies: loguru (imported at module load; logger.remove() then logger.add(
  sys.stderr, level=os.environ.get("LOGURU_LEVEL", "INFO"), format="<green>{time:HH:mm:ss}
  </green> | <level>{level: <8}</level> | <level>{message}</level>"); no records are
  emitted during normal operation). Everything else stdlib: argparse, fnmatch.translate,
  glob, json, mmap, os, re, string, sys, pathlib.Path, typing (TYPE_CHECKING, Any,
  NoReturn). Start with `from __future__ import annotations`; collections.abc
  Iterator/Sequence under `if TYPE_CHECKING:`.
- Shebang (first line above the docstring): the Termux env path
  /data/data/com.termux/files/usr/bin/env followed by "python".

PUBLIC INTERFACE (exact)
- MMAP_THRESHOLD: int = 5 * 1024 * 1024 (files larger than this are read via a read-only
  mmap).
- def _scandir_glob(root: Path, pattern: str, *, recursive: bool = False) -> Iterator[Path]:
  fast os.scandir-based drop-in for Path.glob()/rglob() with identical pattern semantics
  (*, ?, [...]; dotfiles matched; whole-component **; ** never enters symlinked
  directories). Absolute patterns raise NotImplementedError("Non-relative patterns are
  unsupported"); split on "/" dropping empty/"." parts; trailing "/" appends an empty
  part; recursive prepends "**"; non-recursive empty pattern raises
  ValueError(f"Unacceptable pattern: {pattern!r}"); "**" only as a whole component (else
  ValueError "Invalid pattern: '**' can only be an entire path component"); other parts
  matched with re.compile(fnmatch.translate(part)).match; depth-first walk; nothing
  yields when root is not a directory.
- def schema_of(value: Any) -> tuple[Any, ...]: the compatibility key. None -> ("null",);
  bool -> ("boolean",) (tested before numbers); int/float -> ("number",); str ->
  ("string",); list -> ("array", tuple(sorted({schema_of(item) for item in value},
  key=repr))); dict whose values are ALL strings -> ("string_dictionary",) (this is the
  bilingual-dictionary case); any other dict -> ("object", tuple((key, schema_of(item))
  for key, item in sorted(value.items()))); anything else raises TypeError
  f"Unsupported JSON value type: {type(value).__name__}".
- def reject_nonstandard_constant(value: str) -> NoReturn: raises ValueError
  f"Non-standard JSON constant: {value}" - passed as json.loads parse_constant so NaN and
  the infinities are rejected.
- def read_json(path: Path) -> tuple[Any | None, str | None]: open the file in binary;
  when the size exceeds MMAP_THRESHOLD read through mmap with ACCESS_READ, else plain
  read; decode as "utf-8-sig" (BOM tolerated); parse with the strict constant hook;
  return (value, None) or (None, str(error)) for OSError, UnicodeError,
  json.JSONDecodeError or ValueError.
- def merge_values(left: Any, right: Any, conflict_policy: str, conflicts: list[str],
  path: str = '') -> Any: dict+dict -> key-wise union recursing on shared keys (child
  path is f"{path}.{key}" or just key at the root); list+list -> concatenation
  (left + right); otherwise equal values of identical type -> left. Every other
  combination is a conflict: append path or "<root>" to conflicts, then apply the policy
  - "first" -> left, "last" -> right, "list" -> [left, right], anything else (i.e.
  "error") -> ValueError f"Conflicting values for key: {path or '<root>'}". Note 1 ==
  1.0 or True == 1 still conflict because the types must match exactly.
- def dedup_value(value: Any) -> Any: lists drop duplicate items, comparing items by
  their recursive dedup form serialized as json.dumps(..., ensure_ascii=False,
  sort_keys=True, separators=(",", ":")), keeping first occurrences; dicts recurse and
  rebuild with keys sorted by str; scalars pass through.
- def expand_inputs(input_specs: Sequence[str]) -> tuple[list[Path],
  list[tuple[Path, str]]]: expanduser each spec; if it contains glob magic, sorted
  glob.glob(spec, recursive=True) (empty match records (Path(spec), "no files matched")
  as failed); else if it names a directory, sorted _scandir_glob(dir, "*.json",
  recursive=True); else the literal path. Collect unique paths by absolute identity,
  preserving order; return (paths, failed).
- def new_output_path(directory: Path) -> Path: loop generating names of exactly 8 random
  lowercase ascii letters (secrets.choice) + ".json" until one does not exist.
- def write_json_exclusively(path: Path, value: Any, sort_keys: bool = False) -> None:
  open with mode "x" (exclusive creation), encoding utf-8, newline "\n"; json.dump with
  ensure_ascii=False, indent=2, allow_nan=False, sort_keys=sort_keys; then write "\n".
  On OSError/TypeError/ValueError/RecursionError, remove the partially written file
  (unlink missing_ok) if it was created, and re-raise.
- def _build_parser() -> argparse.ArgumentParser; def parse_args(argv: Sequence[str] |
  None = None) -> argparse.Namespace (thin wrapper); def main(argv: Sequence[str] |
  None = None) -> int.

CLI SURFACE
- description "Merge JSON files with matching schemas, including bilingual string
  dictionaries." Positional inputs (nargs="*", default ["."], help "Input JSON files,
  directories, or glob patterns (default: current directory, recursive)"); -o/
  --output-dir (type=Path, default Path.cwd(), help "Directory for a randomly named
  output file (default: current directory)"); -O/--output (type=Path, default None,
  help "Write to this exact path; existing files are not overwritten"); -c/--conflict
  (choices ["last", "first", "list", "error"], default "last", help "How to handle keys
  with different values (default: last)"); -d/--dedup (store_true, help "Remove
  duplicate list items and repeated values after merging"); -s/--sort-keys
  (store_true, help "Sort object keys in the output JSON"); -D/--dry-run
  (store_true, help "Report which files would be merged without writing an output
  file").
- main(): expand inputs; for each path that is not a file record "not a file", for each
  unreadable/unparseable file its error, and for schema failures (TypeError or
  RecursionError from schema_of) the error string; every failed path prints
  f"Skipped {input_path}: {error}" to stderr. When no valid documents remain print
  "Error: no valid JSON input files were found." (stderr) and return 1. Group documents
  by schema; take the largest group (max by length; first group wins ties); when it has
  fewer than two members print "Error: fewer than two valid input files have compatible
  schemas." and return 1. Merge that group's documents in order with merge_values under
  args.conflict, collecting conflicts; ValueError/RecursionError prints f"Error merging
  input files: {error}" and returns 1. Apply --dedup when requested.
- --dry-run prints f"Would merge {len(matching_files)} file(s):", one two-space-indented
  path per member, then f"Found {len(conflicts)} conflicting key(s)." when conflicts
  occurred, then "Not selected because their schemas differ:" with sorted two-space
  indented paths for every valid file outside the chosen group; returns 0.
- Writing: with -O, expanduser the path, mkdir parents, write_json_exclusively
  (FileExistsError propagates to the error handler). Without -O, mkdir the output dir
  and retry new_output_path + write_json_exclusively in a loop while FileExistsError
  occurs. Write errors (OSError, TypeError, ValueError, RecursionError) print
  f"Error writing output: {error}" to stderr and return 1.
- Success report on stdout: f"Merged {len(matching_files)} file(s) into {output_path}";
  when conflicts: f"Resolved {len(conflicts)} conflicting key(s) using --conflict
  {args.conflict}."; when --dedup: "Removed duplicate values from merged output."; when
  --sort-keys: "Sorted object keys in output."; when other-schema files exist:
  "Skipped files with a different schema:" followed by sorted two-space-indented paths.
  Return 0. Guard: raise SystemExit(main()).

EDGE CASES & NON-FUNCTIONAL
- NaN/Infinity constants and BOMs are handled (rejected / stripped) during parsing; a
  failed file never aborts the batch.
- Dict key order in the merged result follows the set-union iteration of keys and is
  therefore unspecified; use --sort-keys (or --dedup, which sorts dict keys) for stable
  ordering. List order is preserved: concatenation, first occurrence wins on dedup.
- Output files are created exclusively ("x") so an existing file is never overwritten;
  partially written files are removed on failure. The random-name path cannot clobber
  existing files.
- Large inputs (> 5 MiB) are read through a read-only mmap; all decoding is UTF-8 with
  BOM tolerance; output is UTF-8, indent 2, trailing newline."""

from __future__ import annotations
import argparse
from fnmatch import translate
import glob
import json
import mmap
import os
from pathlib import Path
import re
import string
import sys
from typing import TYPE_CHECKING, Any, NoReturn

from loguru import logger


if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence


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


logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("LOGURU_LEVEL", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>",
)

MMAP_THRESHOLD: int = 5 * 1024 * 1024


def schema_of(value: Any) -> tuple[Any, ...]:
    if value is None:
        return ("null",)
    if isinstance(value, bool):
        return ("boolean",)
    if isinstance(value, (int, float)):
        return ("number",)
    if isinstance(value, str):
        return ("string",)
    if isinstance(value, list):
        item_schemas = sorted({schema_of(item) for item in value}, key=repr)
        return ("array", tuple(item_schemas))
    if isinstance(value, dict):
        if all(isinstance(item, str) for item in value.values()):
            return ("string_dictionary",)
        properties = tuple((key, schema_of(item)) for key, item in sorted(value.items()))
        return ("object", properties)
    msg = f"Unsupported JSON value type: {type(value).__name__}"
    raise TypeError(msg)


def reject_nonstandard_constant(value: str) -> NoReturn:
    msg = f"Non-standard JSON constant: {value}"
    raise ValueError(msg)


def read_json(path: Path) -> tuple[Any | None, str | None]:
    "Read json."
    try:
        with path.open("rb") as file:
            file_size = os.fstat(file.fileno()).st_size
            if file_size > MMAP_THRESHOLD:
                with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
                    content = mapped[:].decode("utf-8-sig")
            else:
                content = file.read().decode("utf-8-sig")
        value = json.loads(content, parse_constant=reject_nonstandard_constant)
        return value, None
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as error:
        return None, str(error)


def merge_values(left: Any, right: Any, conflict_policy: str, conflicts: list[str], path: str = "") -> Any:
    """Merge values."""
    if isinstance(left, dict) and isinstance(right, dict):
        merged: dict[str, Any] = {}
        for key in left.keys() | right.keys():
            child_path = f"{path}.{key}" if path else key
            if key not in left:
                merged[key] = right[key]
            elif key not in right:
                merged[key] = left[key]
            else:
                merged[key] = merge_values(left[key], right[key], conflict_policy, conflicts, child_path)
        return merged
    if isinstance(left, list) and isinstance(right, list):
        return left + right
    if left == right and type(left) is type(right):
        return left
    conflicts.append(path or "<root>")
    if conflict_policy == "first":
        return left
    if conflict_policy == "last":
        return right
    if conflict_policy == "list":
        return [left, right]
    msg = f"Conflicting values for key: {path or '<root>'}"
    raise ValueError(msg)


def dedup_value(value: Any) -> Any:
    if isinstance(value, list):
        seen: set[str] = set()
        compact: list[Any] = []
        for item in value:
            normalized = dedup_value(item)
            marker = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            if marker not in seen:
                seen.add(marker)
                compact.append(normalized)
        return compact
    if isinstance(value, dict):
        return {key: dedup_value(value[key]) for key in sorted(value.keys(), key=str)}
    return value


def expand_inputs(input_specs: Sequence[str]) -> tuple[list[Path], list[tuple[Path, str]]]:
    """Expand inputs."""
    paths: list[Path] = []
    failed: list[tuple[Path, str]] = []
    seen: set[Path] = set()

    def add(path: Path) -> None:
        identity = path.absolute()
        if identity not in seen:
            paths.append(path)
            seen.add(identity)

    for input_spec in input_specs:
        expanded_spec = str(Path(input_spec).expanduser())
        if glob.has_magic(expanded_spec):
            matches = sorted(glob.glob(expanded_spec, recursive=True))
            if not matches:
                failed.append((Path(input_spec), "no files matched"))
                continue
        elif os.path.isdir(expanded_spec):
            matches = sorted(str(path) for path in _scandir_glob(Path(expanded_spec), "*.json", recursive=True))
        else:
            matches = [expanded_spec]
        for match in matches:
            add(Path(match))
    return paths, failed


def new_output_path(directory: Path) -> Path:
    import secrets

    alphabet = string.ascii_lowercase
    while True:
        filename = "".join(secrets.choice(alphabet) for _ in range(8)) + ".json"
        output_path = directory / filename
        if not output_path.exists():
            return output_path


def write_json_exclusively(path: Path, value: Any, sort_keys: bool = False) -> None:
    "Write json exclusively."
    created = False
    try:
        with path.open("x", encoding="utf-8", newline="\n") as file:
            created = True
            json.dump(value, file, ensure_ascii=False, indent=2, allow_nan=False, sort_keys=sort_keys)
            file.write("\n")
    except (OSError, TypeError, ValueError, RecursionError):
        if created:
            path.unlink(missing_ok=True)
        raise


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Merge JSON files with matching schemas, including bilingual string dictionaries."
    )
    parser.add_argument(
        "inputs",
        nargs="*",
        default=["."],
        help="Input JSON files, directories, or glob patterns (default: current directory, recursive)",
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        type=Path,
        default=Path.cwd(),
        help="Directory for a randomly named output file (default: current directory)",
    )
    parser.add_argument(
        "-O", "--output", type=Path, default=None, help="Write to this exact path; existing files are not overwritten"
    )
    parser.add_argument(
        "-c",
        "--conflict",
        choices=["last", "first", "list", "error"],
        default="last",
        help="How to handle keys with different values (default: last)",
    )
    parser.add_argument(
        "-d",
        "--dedup",
        action="store_true",
        default=False,
        help="Remove duplicate list items and repeated values after merging",
    )
    parser.add_argument(
        "-s", "--sort-keys", action="store_true", default=False, help="Sort object keys in the output JSON"
    )
    parser.add_argument(
        "-D",
        "--dry-run",
        action="store_true",
        default=False,
        help="Report which files would be merged without writing an output file",
    )
    return parser


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    return _build_parser().parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    "Run the command-line interface."
    args = parse_args(argv)
    input_paths, failed = expand_inputs(args.inputs)
    groups: dict[tuple[Any, ...], list[tuple[Path, Any]]] = {}
    for input_path in input_paths:
        if not input_path.is_file():
            failed.append((input_path, "not a file"))
            continue
        value, error = read_json(input_path)
        if error is not None:
            failed.append((input_path, error))
            continue
        try:
            schema = schema_of(value)
        except (TypeError, RecursionError) as schema_error:
            failed.append((input_path, str(schema_error)))
            continue
        groups.setdefault(schema, []).append((input_path, value))
    for input_path, error in failed:
        print(f"Skipped {input_path}: {error}", file=sys.stderr)
    if not groups:
        print("Error: no valid JSON input files were found.", file=sys.stderr)
        return 1
    matching_files = max(groups.values(), key=len)
    if len(matching_files) < 2:
        print("Error: fewer than two valid input files have compatible schemas.", file=sys.stderr)
        return 1
    merged = matching_files[0][1]
    conflicts: list[str] = []
    try:
        for _, value in matching_files[1:]:
            merged = merge_values(merged, value, args.conflict, conflicts)
    except (ValueError, RecursionError) as error:
        print(f"Error merging input files: {error}", file=sys.stderr)
        return 1
    if args.dedup:
        merged = dedup_value(merged)
    merged_paths = {path for path, _ in matching_files}
    valid_paths = {path for group in groups.values() for path, _ in group}
    different_schema_paths = valid_paths - merged_paths
    if args.dry_run:
        print(f"Would merge {len(matching_files)} file(s):")
        for path, _ in matching_files:
            print(f"  {path}")
        if conflicts:
            print(f"Found {len(conflicts)} conflicting key(s).")
        if different_schema_paths:
            print("Not selected because their schemas differ:")
            for path in sorted(different_schema_paths):
                print(f"  {path}")
        return 0
    try:
        if args.output is not None:
            output_path = args.output.expanduser()
            output_path.parent.mkdir(parents=True, exist_ok=True)
            write_json_exclusively(output_path, merged, sort_keys=args.sort_keys)
        else:
            args.output_dir.mkdir(parents=True, exist_ok=True)
            while True:
                output_path = new_output_path(args.output_dir)
                try:
                    write_json_exclusively(output_path, merged, sort_keys=args.sort_keys)
                    break
                except FileExistsError:
                    continue
    except (OSError, TypeError, ValueError, RecursionError) as error:
        print(f"Error writing output: {error}", file=sys.stderr)
        return 1
    print(f"Merged {len(matching_files)} file(s) into {output_path}")
    if conflicts:
        print(f"Resolved {len(conflicts)} conflicting key(s) using --conflict {args.conflict}.")
    if args.dedup:
        print("Removed duplicate values from merged output.")
    if args.sort_keys:
        print("Sorted object keys in output.")
    if different_schema_paths:
        print("Skipped files with a different schema:")
        for path in sorted(different_schema_paths):
            print(f"  {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
