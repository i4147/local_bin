#!/data/data/com.termux/files/usr/bin/env python
import json
import argparse
import re
import sys
from pathlib import Path
from difflib import unified_diff

COLOR_RED = "\033[31m"
COLOR_GREEN = "\033[32m"
COLOR_RESET = "\033[0m"


class MetadataInjector:
    def __init__(self, info_path: Path):
        self.info = self._load_info(info_path)
        self.mappings = {"name": ["author"], "email": ["email"], "github_username": ["url", "repository"]}

    def _load_info(self, path: Path) -> dict:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError) as e:
            print(f"Error loading info file: {e}")
            sys.exit(1)

    def _generate_replacement(self, line: str, in_author_block: bool) -> str:
        pattern = r'^(\s*([\w\d_]+)\s*=\s*["\'])(.*)(["\']\s*)$'
        match = re.match(pattern, line)
        if not match:
            return line

        prefix, key, old_val, suffix = match.groups()
        for info_key, possible_keys in self.mappings.items():
            if key in possible_keys:
                if key == "name" and not in_author_block:
                    continue
                new_val = self.info.get(info_key, old_val)
                if info_key == "github_username" and "github.com" not in new_val:
                    new_val = f"https://github.com/{new_val}"
                return f"{prefix}{new_val}{suffix}"
        return line

    def _inject_pyproject_structure(self, content: str) -> str:
        """
        Intelligently inserts missing metadata into the [project] section
        to ensure it is correctly parsed by build tools.
        """
        github_user = self.info.get("github_username", "user")
        author_name = self.info.get("name", "Unknown")
        author_email = self.info.get("email", "unknown@example.com")

        authors_line = f'authors = [{{ name = "{author_name}", email = "{author_email}" }}]\n'
        urls_block = (
            f"[project.urls]\n"
            f'Homepage = "https://github.com/{github_user}"\n'
            f'Repository = "https://github.com/{github_user}"\n'
            f'Documentation = "https://github.com/{github_user}"\n'
            f'Issues = "https://github.com/{github_user}/issues"\n'
        )

        lines = content.splitlines(keepends=True)

        # 1. Handle authors (must be inside [project])
        if "authors =" not in content:
            project_index = -1
            for i, line in enumerate(lines):
                if line.strip() == "[project]":
                    project_index = i
                    break

            if project_index != -1:
                # Insert immediately after [project] header
                lines.insert(project_index + 1, authors_line)
            else:
                # Create [project] section at the top
                lines.insert(0, "[project]\n" + authors_line)

        # 2. Handle [project.urls] (this is its own table, can go at the end,
        # but safer to put it before other [tool] sections)
        if "[project.urls]" not in content:
            # Find first [tool] section to insert before it, or just append
            tool_index = -1
            for i, line in enumerate(lines):
                if line.strip().startswith("[tool."):
                    tool_index = i
                    break

            if tool_index != -1:
                lines.insert(tool_index, "\n" + urls_block)
            else:
                lines.append("\n" + urls_block)

        return "".join(lines).strip() + "\n"

    def process_files(self, dry_run: bool, diff: bool, write: bool, roots=None):
        target_files = {"pyproject.toml", "setup.py", "setup.cfg"}
        files_changed = 0
        root_dirs = [Path(r) for r in (roots or [Path(".")])]

        all_paths = [path for root_dir in root_dirs for path in root_dir.rglob("*")]
        for path in all_paths:
            if path.name not in target_files:
                continue

            original_content = path.read_text(encoding="utf-8")

            # Phase 1: Update existing values
            lines = original_content.splitlines(keepends=True)
            new_lines = []
            in_author_block = False
            for line in lines:
                if "authors =" in line or "[project.authors]" in line:
                    in_author_block = True
                elif line.strip().startswith("[") and not line.strip().startswith("[project.authors]"):
                    in_author_block = False
                new_lines.append(self._generate_replacement(line, in_author_block))
                if in_author_block and "authors =" in line and "]" in line:
                    in_author_block = False

            processed_content = "".join(new_lines)

            # Phase 2: Structural Injection for pyproject.toml
            if path.name == "pyproject.toml":
                processed_content = self._inject_pyproject_structure(processed_content)

            if original_content != processed_content:
                files_changed += 1
                if diff:
                    self._print_diff(path, original_content, processed_content)
                if write and not dry_run:
                    path.write_text(processed_content, encoding="utf-8")

        return files_changed

    def _print_diff(self, path: Path, old: str, new: str):
        print(f"\n--- {path} ---")
        diff = unified_diff(
            old.splitlines(keepends=True), new.splitlines(keepends=True), fromfile="original", tofile="updated"
        )
        for line in diff:
            if line.startswith("-"):
                print(f"{COLOR_RED}{line}{COLOR_RESET}", end="")
            elif line.startswith("+"):
                print(f"{COLOR_GREEN}{line}{COLOR_RESET}", end="")
            else:
                print(line, end="")


def main():
    parser = argparse.ArgumentParser(
        description="Inject personal metadata into Python packaging files.", epilog="Example: python inject.py -w -d"
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("-w", "--write", action="store_true", help="Update files in-place")
    group.add_argument("-n", "--dry-run", action="store_true", help="Preview changes")
    parser.add_argument("-d", "--diff", action="store_true", help="Show colored differences")
    parser.add_argument("-c", "--check", action="store_true", help="Exit non-zero if changes needed")
    parser.add_argument(
        "paths", nargs="*", default=["."], help="director(ies) to scan (default: current directory, recursive)"
    )

    args = parser.parse_args()
    injector = MetadataInjector(Path.home() / ".myinfo")
    changes = injector.process_files(args.dry_run, args.diff, args.write, roots=args.paths)

    if args.check and changes > 0:
        print(f"Check failed: {changes} files need updates.")
        sys.exit(1)

    if not args.dry_run and not args.check:
        print(f"Processed. {changes} files updated.")


if __name__ == "__main__":
    main()
