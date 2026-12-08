#!/data/data/com.termux/files/usr/bin/env python
from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

from dh import SKIP_DIRS, unique_path
from loguru import logger


SCRIPT_NAME: str = Path(__file__).name


def configure_logging() -> None:
    logger.remove()
    logger.add(sys.stdout, format="{message}", level="INFO", filter=lambda r: r["level"].no < 40)
    logger.add(sys.stderr, format="{message}", level="ERROR")


def should_skip(path: Path) -> bool:
    if path.is_symlink():
        return True
    return any(part in SKIP_DIRS for part in path.parts)


def rename_names(
    transform: Callable[[str], str],
    dry_run: bool,
    recursive: bool,
    current_path: Path,
) -> int:
    renamed_count: int = 0
    try:
        items: list[Path] = list(current_path.iterdir())
    except PermissionError:
        logger.error(f"Permission denied: {current_path}")
        return renamed_count

    for item in items:
        if should_skip(item):
            continue
        new_name: str = transform(item.name)
        if new_name != item.name:
            if not new_name.strip():
                logger.warning(f"Skipping '{item.name}': new name would be empty")
            else:
                new_path: Path = current_path / new_name
                if new_path.exists():
                    new_path = unique_path(new_path)
                if dry_run:
                    logger.info(f"[DRY RUN] Would rename: {item.name} -> {new_name}")
                else:
                    try:
                        item.rename(new_path)
                        logger.info(f"{item.name} -> {new_name}")
                        renamed_count += 1
                        item = new_path
                    except OSError as e:
                        logger.error(f"Error renaming '{item.name}': {e}")
        if recursive and item.is_dir():
            renamed_count += rename_names(transform, dry_run, recursive, item)
    return renamed_count


def rename_by_template(
    template: str,
    dry_run: bool,
    recursive: bool,
    current_path: Path,
) -> int:
    renamed_count: int = 0
    try:
        files: list[Path] = sorted(
            f for f in current_path.iterdir() if f.is_file() and not should_skip(f) and f.name != SCRIPT_NAME
        )
    except PermissionError:
        logger.error(f"Permission denied: {current_path}")
        return renamed_count

    if files:
        file_count: int = len(files)
        padding: int = 1 if file_count < 10 else 2 if file_count < 100 else 3 if file_count < 1000 else 4
        for i, path in enumerate(files, 1):
            new_name: str = f"{template}{str(i).zfill(padding)}{path.suffix}"
            if new_name == path.name:
                continue
            new_path: Path = current_path / new_name
            if new_path.exists():
                new_path = unique_path(new_path)
            if dry_run:
                logger.info(f"[DRY RUN] Would rename: {path.name} -> {new_name}")
            else:
                try:
                    path.rename(new_path)
                    logger.info(f"{path.name} -> {new_name}")
                    renamed_count += 1
                except OSError as e:
                    logger.error(f"Error renaming '{path.name}': {e}")

    if recursive:
        try:
            for item in current_path.iterdir():
                if item.is_dir() and not should_skip(item):
                    renamed_count += rename_by_template(template, dry_run, recursive, item)
        except PermissionError:
            logger.error(f"Permission denied accessing subdirectory in {current_path}")
    return renamed_count


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Rename files and directories using pathlib.",
        epilog=(
            "examples:\n"
            '  python pnr.py -r "old_string"\n'
            "  python pnr.py --remove=-master --dry-run\n"
            "  python pnr.py -s old new --recursive\n"
            "  python pnr.py -t photo_ --recursive"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "-r",
        "--remove",
        metavar="STRING",
        help="Remove specified string from file and directory names.",
    )
    mode.add_argument(
        "-s",
        "--replace",
        nargs=2,
        metavar=("STR1", "STR2"),
        help="Replace STR1 with STR2 in file and directory names.",
    )
    mode.add_argument(
        "-t",
        "--template",
        metavar="NAME",
        help="Rename files using template with sequential numbering.",
    )
    parser.add_argument(
        "-d",
        "--dry-run",
        action="store_true",
        help="Show what would be renamed without actually doing it.",
    )
    parser.add_argument(
        "-R",
        "--recursive",
        action="store_true",
        help="Process directories recursively.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_logging()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.remove == "":
        parser.error("-r/--remove requires a non-empty string")

    cwd: Path = Path.cwd()
    logger.info(f"Working in directory: {cwd}")
    if args.recursive:
        logger.info("Recursive mode enabled")
    if args.dry_run:
        logger.info("DRY RUN MODE - No actual changes will be made\n")

    try:
        if args.remove is not None:
            target: str = args.remove
            logger.info(f"Removing '{target}' from names...")
            count = rename_names(lambda name: name.replace(target, ""), args.dry_run, args.recursive, cwd)
        elif args.replace is not None:
            str1, str2 = args.replace
            logger.info(f"Replacing '{str1}' with '{str2}' in names...")
            count = rename_names(lambda name: name.replace(str1, str2), args.dry_run, args.recursive, cwd)
        else:
            logger.info(f"Renaming files using template '{args.template}'...")
            count = rename_by_template(args.template, args.dry_run, args.recursive, cwd)
        logger.info(f"\nOperation completed. {count} items processed.")
    except KeyboardInterrupt:
        logger.error("\nOperation cancelled by user.")
        return 1
    except Exception as e:
        logger.error(f"An error occurred: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
