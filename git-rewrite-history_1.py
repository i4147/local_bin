#!/data/data/com.termux/files/usr/bin/env python

"""Read-only planner for safe Git history rewrites (Python 3.11+).

This program never rewrites or pushes a repository. It inspects a temporary
mirror clone and prints a plan for a human to review and execute separately.
"""

from __future__ import annotations

import argparse
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass
class RepoFacts:
    commits: int
    objects: int
    authors: int
    signed_commits: list[str]
    tags: list[tuple[str, str]]
    refs: list[str]
    path_commits: set[str]
    large_blobs: list[tuple[str, int, str]]


def run(
    args: list[str],
    *,
    cwd: str | Path | None = None,
    input_text: str | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run a command without a shell."""
    result = subprocess.run(
        args,
        cwd=cwd,
        input=input_text,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if check and result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"{shlex.join(args)} failed: {detail}")
    return result


def parse_size(value: str) -> int:
    """Parse a byte count such as 5000000, 5M, or 2G (binary suffixes)."""
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([KMGTP]?)B?\s*", value, re.I)
    if not match:
        raise argparse.ArgumentTypeError(f"invalid size {value!r}; use a number optionally followed by K, M, or G")
    amount = float(match.group(1))
    unit = match.group(2).upper()
    power = {"": 0, "K": 1, "M": 2, "G": 3, "T": 4, "P": 5}[unit]
    return int(amount * (1024**power))


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{size} B"
        value /= 1024
    return f"{size} B"


def inspect_repo(repo_dir: Path, threshold: int, remove_paths: list[str]) -> RepoFacts:

    def git(*args: str, input_text: str | None = None) -> str:
        return run(["git", *args], cwd=repo_dir, input_text=input_text).stdout

    commits = int(git("rev-list", "--all", "--count").strip() or "0")

    object_ids = git("cat-file", "--batch-all-objects", "--batch-check=%(objectname)").splitlines()
    objects = len(object_ids)

    author_lines = git("log", "--all", "--format=%an%x09%ae").splitlines()
    authors = len({line for line in author_lines if line.strip()})

    signature_lines = git("log", "--all", "--format=%H%x09%G?").splitlines()
    # %G? is N for unsigned commits; all other statuses indicate a signature
    # (including signatures Git cannot currently validate).
    signed_commits = []
    for line in signature_lines:
        parts = line.split("\t", 1)
        if len(parts) == 2 and parts[1] != "N":
            signed_commits.append(f"{parts[0]} (signature status {parts[1]})")

    tag_lines = git(
        "for-each-ref",
        "--format=%(refname:strip=2)%09%(objectname)",
        "refs/tags",
    ).splitlines()
    tags: list[tuple[str, str]] = []
    for line in tag_lines:
        parts = line.split("\t", 1)
        if len(parts) != 2:
            continue
        name = parts[0]
        target = git("rev-parse", f"refs/tags/{name}^{{}}").strip()
        tags.append((name, target))

    refs = [
        line.strip()
        for line in git("for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes").splitlines()
        if line.strip()
    ]

    path_commits: set[str] = set()
    for path in remove_paths:
        # Literal pathspec prevents special characters in user input from
        # being interpreted as Git pathspec patterns.
        output = git(
            "log",
            "--all",
            "--full-history",
            "--format=%H",
            "--",
            f":(literal){path}",
        )
        path_commits.update(line.strip() for line in output.splitlines() if line.strip())

    # Enumerate reachable objects once, then ask cat-file for their types/sizes
    # in a single batch. Only blob objects count toward the size filter.
    reachable = git("rev-list", "--objects", "--all").splitlines()
    oids = list(dict.fromkeys(line.split(" ", 1)[0] for line in reachable if line))
    metadata = git(
        "cat-file",
        "--batch-check=%(objectname) %(objecttype) %(objectsize)",
        input_text="".join(f"{oid}\n" for oid in oids),
    )
    object_paths: dict[str, str] = {}
    for line in reachable:
        parts = line.split(" ", 1)
        if len(parts) == 2:
            object_paths.setdefault(parts[0], parts[1])

    large_blobs: list[tuple[str, int, str]] = []
    for line in metadata.splitlines():
        parts = line.split(" ", 2)
        if len(parts) != 3 or parts[1] != "blob":
            continue
        oid, _, raw_size = parts
        size = int(raw_size)
        if size > threshold:
            large_blobs.append((oid, size, object_paths.get(oid, "(path unknown)")))

    return RepoFacts(
        commits=commits,
        objects=objects,
        authors=authors,
        signed_commits=signed_commits,
        tags=tags,
        refs=refs,
        path_commits=path_commits,
        large_blobs=large_blobs,
    )


def filter_repo_command(remove_paths: list[str], threshold: int | None) -> list[str]:
    command = ["git", "filter-repo"]
    for path in remove_paths:
        command.extend(["--path", path])
    if remove_paths:
        command.append("--invert-paths")
    if threshold is not None:
        command.extend(["--strip-blobs-bigger-than", f"{threshold}"])
    return command


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="rewrite-plan",
        description="Inspect a repository and print a read-only history rewrite plan.",
    )
    parser.add_argument(
        "-r",
        "--repo",
        default=".",
        help="local repository path or clone URL (default: current directory)",
    )
    parser.add_argument(
        "-R",
        "--remove",
        action="append",
        default=[],
        metavar="path:PATH",
        help="remove a path from history; repeatable, e.g. path:secrets/",
    )
    parser.add_argument(
        "-b",
        "--bigger-than",
        type=parse_size,
        metavar="SIZE",
        help="plan to strip blobs larger than SIZE, e.g. 5M",
    )
    parser.add_argument(
        "-a",
        "--analyze",
        action="store_true",
        help="include local tags, signatures, refs, and contributor counts",
    )
    parser.add_argument(
        "-k",
        "--keep-backup",
        default="30d",
        help="retention recommendation for a separately created backup (default: 30d)",
    )
    args = parser.parse_args()

    remove_paths: list[str] = []
    for item in args.remove:
        if not item.startswith("path:") or not item[5:]:
            parser.error("--remove must use the form path:PATH")
        path = item[5:]
        if path.startswith("/") or ".." in Path(path).parts:
            parser.error(f"unsafe or non-repository path: {path!r}")
        remove_paths.append(path)

    if not remove_paths and args.bigger_than is None:
        parser.error("specify at least one --remove path:PATH or --bigger-than SIZE")

    git_executable = shutil.which("git")
    if not git_executable:
        print("ERROR: Git is not installed or is not on PATH.", file=sys.stderr)
        return 2

    source = args.repo
    source_path = Path(source).expanduser()
    if source_path.exists():
        source = str(source_path.resolve())
        check = run(
            ["git", "-C", source, "rev-parse", "--git-dir"],
            check=False,
        )
        if check.returncode:
            print(f"ERROR: {source!r} is not a Git repository.", file=sys.stderr)
            return 2

    filter_repo = shutil.which("git-filter-repo")
    if not filter_repo:
        # It may also be installed as a Git subcommand.
        probe = run(["git", "filter-repo", "--version"], check=False)
        if probe.returncode:
            print(
                "WARNING: git-filter-repo was not found. The plan can be reviewed, "
                "but execution requires installing git-filter-repo.",
                file=sys.stderr,
            )
            print(
                "Install hint: https://github.com/newren/git-filter-repo",
                file=sys.stderr,
            )

    try:
        with tempfile.TemporaryDirectory(prefix="rewrite-plan-") as temp:
            mirror = Path(temp) / "inspection.git"
            print(f"Inspecting a temporary mirror clone of: {source}")
            run(["git", "clone", "--mirror", "--", source, str(mirror)])
            facts = inspect_repo(mirror, args.bigger_than or 0, remove_paths)

            print()
            print(f"PLAN  rewrite mirror history ({facts.commits:,} reachable commits, {facts.objects:,} objects)")
            if remove_paths:
                print(f"  Paths to remove: {', '.join(remove_paths)}")
                print(
                    f"  Commits touching those paths: "
                    f"{len(facts.path_commits):,} "
                    "(not the final count of commits whose hashes will change)"
                )
            if args.bigger_than is not None:
                print(f"  Blobs larger than {human_size(args.bigger_than)}: {len(facts.large_blobs):,}")
                for oid, size, path in facts.large_blobs[:20]:
                    print(f"    {oid}  {human_size(size):>10}  {path}")
                if len(facts.large_blobs) > 20:
                    print(f"    ... and {len(facts.large_blobs) - 20:,} more")

            if args.analyze:
                print("\nLOCAL CONSEQUENCES")
                print(f"  Distinct author name/email pairs: {facts.authors:,}")
                print(f"  Signed commits found: {len(facts.signed_commits):,}")
                for commit in facts.signed_commits[:20]:
                    print(f"    {commit}")
                if len(facts.signed_commits) > 20:
                    print(f"    ... and {len(facts.signed_commits) - 20:,} more")

                print(f"  Local tags: {len(facts.tags):,}")
                for name, target in facts.tags:
                    print(f"    {name} -> {target}")

                print(f"  Local branch/remote refs: {len(facts.refs):,}")
                for ref in facts.refs[:30]:
                    print(f"    {ref}")
                if len(facts.refs) > 30:
                    print(f"    ... and {len(facts.refs) - 30:,} more")

                print("  Open PRs, forks, and CI caches: NOT checked.")
                print("    This read-only local planner does not query a hosting provider.")

            command = filter_repo_command(remove_paths, args.bigger_than)
            print("\nPROPOSED COMMAND (not run)")
            print(f"  {shlex.join(command)}")

            backup = f"./backup-YYYYMMDD-HHMMSS.git"
            rewritten = "./rewritten.git"
            print("\nSAFE PROCEDURE (review and execute separately)")
            print(f"  1. Create and retain a backup mirror for {args.keep_backup}:")
            print(f"     git clone --mirror -- {shlex.quote(source)} {shlex.quote(backup)}")
            print("     Restore source refs from that backup only after reviewing the situation.")
            print("  2. Create a separate working mirror; never rewrite the source in place:")
            print(f"     git clone --mirror -- {shlex.quote(backup)} {shlex.quote(rewritten)}")
            print(f"     cd {shlex.quote(rewritten)}")
            print(f"     {shlex.join(command)}")
            print("  3. Verify before pushing:")
            print("     git fsck --full")
            print("     git rev-list --all --count")
            print("     git cat-file --batch-all-objects --batch-check")
            print("     git for-each-ref --format='%(refname) %(objectname)'")
            print("  4. Rotate every secret that appeared in the removed history.")
            print("     Rewriting history does not revoke or un-leak a secret.")
            print("  5. Coordinate PR rebases, tag recreation, cache invalidation, and forks.")
            print("     Do not force-push until owners have reviewed and approved the plan.")
            print("\nDRY-RUN: source repository was not modified; no backup was created; no rewrite was run.")

    except (OSError, RuntimeError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
