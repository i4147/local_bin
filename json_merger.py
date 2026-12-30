#!/data/data/com.termux/files/usr/bin/env python

"""
Merge JSON files with matching schemas, including bilingual string
dictionaries.

"""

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
