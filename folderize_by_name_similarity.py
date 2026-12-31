#!/data/data/com.termux/files/usr/bin/env python
"""folderize.py: regroup files in a directory tree into folders by filename similarity.

Every visible file is staged, empty directories are removed bottom-up, and
new group folders are created. Hidden entries (names starting with '.') are
never touched, so a directory that still holds one (for example .git) stays.
"""
from __future__ import annotations

import argparse
import difflib
import multiprocessing as mp
import os
import re
import shutil
import sys
from collections import Counter
from pathlib import Path

STAGING_NAME = ".folderize_staging"
MISC_NAME = "_misc"
MAX_FOLDER_LEN = 60
_DIGITS = re.compile(r"\d+")
_NON_ALNUM = re.compile(r"[\W_]+")

EPILOG = """examples:
  python3 folderize.py --dry-run                  preview the plan for '.'
  python3 folderize.py -y                         apply without prompting
  python3 folderize.py ~/Downloads -t 0.9 -w 4    stricter matching, 4 workers
"""


def normalize(filename: str) -> str:
    """'Invoice_2023-Final (v2).pdf' -> 'invoice final v'."""
    stem = Path(filename).stem.lower()
    stem = _DIGITS.sub(" ", stem)
    stem = _NON_ALNUM.sub(" ", stem)
    return " ".join(stem.split())


def blocking_key(norm: str) -> str:
    """Two-character prefix used to split files into independent buckets."""
    return norm.replace(" ", "")[:2] or "#"


def cluster_bucket(task: tuple[list[tuple[str, str]], float]):
    """Greedy single-pass clustering of one bucket. Runs in a worker process."""
    items, threshold = task
    clusters: list[tuple[str, list[str]]] = []  # (representative_norm, member_paths)
    matcher = difflib.SequenceMatcher(None, autojunk=False)
    for path, norm in items:
        matcher.set_seq2(norm)  # cache the expensive part once per file
        best, best_score = -1, 0.0
        for idx, (rep, _) in enumerate(clusters):
            matcher.set_seq1(rep)
            if matcher.real_quick_ratio() < threshold or matcher.quick_ratio() < threshold:
                continue  # cheap upper bounds rule this pair out
            score = matcher.ratio()
            if score > best_score:
                best, best_score = idx, score
        if best >= 0 and best_score >= threshold:
            clusters[best][1].append(path)
        else:
            clusters.append((norm, [path]))
    return clusters


def build_clusters(files: list[Path], threshold: float, workers: int):
    buckets: dict[str, list[tuple[str, str]]] = {}
    for path in files:
        norm = normalize(path.name)
        buckets.setdefault(blocking_key(norm), []).append((str(path), norm))
    tasks = [(items, threshold) for items in buckets.values()]

    clusters: list[tuple[str, list[str]]] = []
    if workers > 1 and len(tasks) > 1:
        try:
            with mp.Pool(workers) as pool:
                for result in pool.imap_unordered(cluster_bucket, tasks, chunksize=1):
                    clusters.extend(result)
            return clusters
        except (OSError, ImportError, NotImplementedError) as exc:
            print(f"multiprocessing unavailable ({exc}); running sequentially",
                  file=sys.stderr)
            clusters = []
    for task in tasks:
        clusters.extend(cluster_bucket(task))
    return clusters


def name_groups(clusters) -> dict[str, str]:
    """Map each file path (as str) to its target folder name."""
    plan: dict[str, str] = {}
    used = {MISC_NAME, STAGING_NAME}
    for rep, members in clusters:
        if len(members) == 1:
            plan[members[0]] = MISC_NAME  # singletons do not earn a folder
            continue
        base = rep.replace(" ", "_")[:MAX_FOLDER_LEN].strip("_") or "group"
        name, n = base, 2
        while name in used:
            name = f"{base}_{n}"
            n += 1
        used.add(name)
        for member in members:
            plan[member] = name
    return plan


def scan(root: Path, script: Path) -> tuple[list[Path], list[Path]]:
    """Return (files, directories) under root, skipping hidden entries and the script."""
    files: list[Path] = []
    dirs: list[Path] = []
    stack = [root]
    while stack:
        current = stack.pop()
        for entry in current.iterdir():
            if entry.name.startswith("."):
                continue
            if entry.is_dir() and not entry.is_symlink():
                dirs.append(entry)
                stack.append(entry)
            elif entry != script:
                files.append(entry)  # regular files and symlinks move as-is
    return files, dirs


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    n = 1
    while True:
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        if not candidate.exists():
            return candidate
        n += 1


def run(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    script = Path(__file__).resolve()
    files, dirs = scan(root, script)
    if not files:
        print("No files to folderize.")
        return 0

    plan = name_groups(build_clusters(files, args.threshold, args.workers))
    summary = Counter(plan[str(f)] for f in files)

    print(f"Plan for {root}: {len(files)} files into {len(summary)} folders")
    for folder, count in sorted(summary.items()):
        print(f"  {folder}/  ({count} files)")
    if args.dry_run:
        print("[dry-run] nothing was changed.")
        return 0
    if not args.yes:
        if input("Proceed? [y/N] ").strip().lower() != "y":
            print("Aborted.")
            return 1

    # Phase 1: stage every file so no folder name can collide with live data.
    staging = root / STAGING_NAME
    staging.mkdir()
    staged = []
    for idx, src in enumerate(files):
        dst = staging / f"{idx:09d}"
        shutil.move(str(src), str(dst))
        staged.append((dst, src.name, plan[str(src)]))

    # Phase 2: remove the old tree, deepest directories first. rmdir only
    # succeeds on empty directories, so anything left behind is kept safe.
    for d in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
        try:
            d.rmdir()
        except OSError:
            pass

    # Phase 3: build the new tree from the staged files.
    for staged_path, original, folder in staged:
        target_dir = root / folder
        target_dir.mkdir(exist_ok=True)
        shutil.move(str(staged_path), str(unique_path(target_dir / original)))

    try:
        staging.rmdir()
    except OSError:
        print(f"warning: {staging} is not empty; inspect it manually", file=sys.stderr)
    print("Done.")
    return 0


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Regroup files in a directory tree into folders by filename similarity.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("root", nargs="?", default=".",
                        help="directory to process (default: .)")
    parser.add_argument("-t", "--threshold", type=float, default=0.8,
                        help="similarity from 0 to 1 needed to share a folder (default: 0.8)")
    parser.add_argument("-w", "--workers", type=int, default=os.cpu_count() or 1,
                        help="worker processes for clustering (default: CPU count)")
    parser.add_argument("-n", "--dry-run", action="store_true",
                        help="show the plan and change nothing")
    parser.add_argument("-y", "--yes", action="store_true",
                        help="skip the confirmation prompt")
    args = parser.parse_args(argv)
    if not 0 < args.threshold <= 1:
        parser.error("--threshold must be in the range (0, 1]")
    if args.workers < 1:
        parser.error("--workers must be at least 1")
    if not Path(args.root).is_dir():
        parser.error(f"not a directory: {args.root}")
    return args


if __name__ == "__main__":
    sys.exit(run(parse_args()))
