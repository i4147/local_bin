#!/data/data/com.termux/files/usr/bin/env python

"""
Assemble a local, multi-repository standup summary.

Requires Python 3.11+ and Git.
The GitHub CLI (gh) is optional.

"""

from __future__ import annotations
import argparse
import contextlib
from dataclasses import asdict, dataclass
from datetime import datetime, time, timedelta, timezone
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any


SKIP_DIRS: set[str] = {".git", ".hg", ".svn", ".venv", "venv", "node_modules", "build", "dist", "__pycache__"}
WIP_RE = re.compile(r"(?i)(?:^|\b)(?:wip|work in progress)(?:\b|:)")
PR_RE = re.compile(r"\(#(\d+)\)")
TRAILER_RE = re.compile(r"(?im)^Blocked-by:\s*(.+?)\s*$")


@dataclass
class Commit:
    sha: str
    email: str
    authored_at: datetime
    subject: str
    body: str
    parents: str


@dataclass
class Repo:
    path: Path
    name: str
    common_dir: str
    remote_url: str | None
    pr_base_url: str | None
    pr_kind: str | None


@dataclass
class Item:
    text: str
    url: str | None = None


def run(args: list[str], *, cwd: Path | None = None, timeout: float = 5) -> subprocess.CompletedProcess[bytes] | None:
    try:
        return subprocess.run(
            args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def decode(value: bytes) -> str:
    return value.decode("utf-8", errors="replace")


def git_text(repo: Path, *args: str, timeout: float = 5) -> str | None:
    result = run(["git", *args], cwd=repo, timeout=timeout)
    if result is None or result.returncode:
        return None
    return decode(result.stdout).strip()


def common_git_dir(path: Path) -> str | None:
    result = run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=path)
    if result is None or result.returncode:
        result = run(["git", "rev-parse", "--git-common-dir"], cwd=path)
    if result is None or result.returncode:
        return None

    value = Path(decode(result.stdout).strip())
    if not value.is_absolute():
        value = path / value
    try:
        return str(value.resolve())
    except OSError:
        return str(value.absolute())


def load_ignore_patterns(root: Path) -> list[str]:
    path = root / ".standupignore"
    if not path.is_file():
        return []
    try:
        return [
            line.strip()
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
    except OSError:
        return []


def is_ignored(relative_path: str, patterns: list[str]) -> bool:
    candidate = relative_path.replace(os.sep, "/").strip("/")
    for pattern in patterns:
        pattern = pattern.replace("\\", "/").strip("/")
        if fnmatch.fnmatch(candidate, pattern) or fnmatch.fnmatch(candidate + "/", pattern.rstrip("/") + "/"):
            return True
        if pattern.endswith("/") and (candidate == pattern.rstrip("/") or candidate.startswith(pattern)):
            return True
    return False


def remote_info(repo_path: Path) -> tuple[str | None, str | None, str | None]:
    from urllib.parse import urlsplit

    remote = git_text(repo_path, "remote", "get-url", "origin")
    if not remote:
        return None, None, None

    # Convert common SCP-style SSH remotes to a URL for parsing.
    if re.match(r"^[^/@:]+@[^/:]+:", remote):
        user_host, path = remote.split(":", 1)
        host = user_host.rsplit("@", 1)[-1]
        remote = f"https://{host}/{path}"

    parsed = urlsplit(remote)
    host = (parsed.hostname or "").lower()
    path = parsed.path.strip("/").removesuffix(".git")
    if not host or not path:
        return remote, None, None

    if host in {"github.com", "www.github.com"}:
        return remote, f"https://{host}/{path}/pull", "github"
    if host in {"gitlab.com", "www.gitlab.com"}:
        return remote, f"https://{host}/{path}/-/merge_requests", "gitlab"
    return remote, None, None


def discover_repos(root: Path, max_depth: int) -> list[Repo]:
    root = root.expanduser().resolve()
    patterns = load_ignore_patterns(root)
    found: dict[str, Repo] = {}

    def on_walk_error(_: OSError) -> None:
        return

    for current, dirs, _files in os.walk(root, topdown=True, followlinks=False, onerror=on_walk_error):
        path = Path(current)
        try:
            depth = len(path.relative_to(root).parts)
        except ValueError:
            dirs[:] = []
            continue

        rel = path.relative_to(root).as_posix()
        if rel != "." and is_ignored(rel, patterns):
            dirs[:] = []
            continue

        dirs[:] = [
            name
            for name in dirs
            if name not in SKIP_DIRS
            and not (path / name).is_symlink()
            and not is_ignored((path / name).relative_to(root).as_posix(), patterns)
        ]

        if depth > max_depth:
            dirs[:] = []
            continue

        if (path / ".git").exists():
            common = common_git_dir(path)
            if common:
                remote, pr_base, pr_kind = remote_info(path)
                found.setdefault(
                    common,
                    Repo(
                        path=path,
                        name=path.name,
                        common_dir=common,
                        remote_url=remote,
                        pr_base_url=pr_base,
                        pr_kind=pr_kind,
                    ),
                )
                # Do not descend into a repository looking for nested repos.
                dirs[:] = []

    return sorted(found.values(), key=lambda repo: str(repo.path).casefold())


def get_identity(author_override: str | None) -> str | None:
    if author_override:
        return author_override.strip().casefold()

    result = run(["git", "config", "--get", "user.email"])
    if result is None or result.returncode:
        return None
    email = decode(result.stdout).strip()
    return email.casefold() if email else None


def parse_datetime(value: str, local_tz: Any, now: datetime) -> datetime:
    """Parse common standup time expressions into an aware local datetime."""
    text = value.strip()
    lowered = text.casefold()

    if lowered == "yesterday":
        day = now.date() - timedelta(days=1)
        return datetime.combine(day, time.min, tzinfo=local_tz)
    if lowered == "today":
        return datetime.combine(now.date(), time.min, tzinfo=local_tz)

    # "yesterday 18:00", "today 9am"
    match = re.fullmatch(r"(yesterday|today)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", lowered)
    if match:
        day_word, hour_text, minute_text, meridiem = match.groups()
        hour = int(hour_text)
        minute = int(minute_text or 0)
        if meridiem:
            if not 1 <= hour <= 12 or minute > 59:
                msg = f"Invalid time: {value}"
                raise ValueError(msg)
            hour = (hour % 12) + (12 if meridiem == "pm" else 0)
        elif hour > 23 or minute > 59:
            msg = f"Invalid time: {value}"
            raise ValueError(msg)
        day = now.date() - timedelta(days=1) if day_word == "yesterday" else now.date()
        return datetime.combine(day, time(hour, minute), tzinfo=local_tz)

    # A time on its own means that time today in the user's local timezone.
    match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)", lowered)
    if match:
        hour_text, minute_text, meridiem = match.groups()
        hour = int(hour_text)
        minute = int(minute_text or 0)
        if not 1 <= hour <= 12 or minute > 59:
            msg = f"Invalid time: {value}"
            raise ValueError(msg)
        hour = (hour % 12) + (12 if meridiem == "pm" else 0)
        return datetime.combine(now.date(), time(hour, minute), tzinfo=local_tz)

    # Relative expressions such as "2 hours ago" or "3 days ago".
    match = re.fullmatch(r"(\d+)\s*(minute|minutes|min|m|hour|hours|hr|h|day|days|d)\s+ago", lowered)
    if match:
        amount = int(match.group(1))
        unit = match.group(2)
        seconds = amount * (
            60 if unit in {"minute", "minutes", "min", "m"} else 3600 if unit in {"hour", "hours", "hr", "h"} else 86400
        )
        return now - timedelta(seconds=seconds)

    # ISO-8601 datetime; a naive value is interpreted in the local timezone.
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        msg = (
            f"Unsupported --since value {value!r}. Try 'yesterday', 'yesterday 18:00', '9am', or an ISO-8601 datetime."
        )
        raise ValueError(msg) from exc
    return parsed.replace(tzinfo=local_tz) if parsed.tzinfo is None else parsed


def parse_window(value: str) -> timedelta:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(m|min|minutes?|h|hours?|d|days?)\s*", value, re.IGNORECASE)
    if not match:
        msg = "Invalid --window. Use a value such as 24h, 90m, or 2d."
        raise ValueError(msg)
    amount = float(match.group(1))
    unit = match.group(2).casefold()
    seconds = amount * (
        60 if unit in {"m", "min", "minute", "minutes"} else 3600 if unit in {"h", "hour", "hours"} else 86400
    )
    return timedelta(seconds=seconds)


def read_commits(repo: Repo, since: datetime, author_email: str) -> list[Commit]:
    # The Git-side filter keeps normal, large histories fast. The exact author
    # timestamp and email are checked again below.
    git_since = since.astimezone(timezone.utc).isoformat()
    result = run(
        ["git", "log", "--no-merges", f"--since={git_since}", "--format=%H%x00%ae%x00%aI%x00%s%x00%b%x00%P%x00"],
        cwd=repo.path,
        timeout=10,
    )
    if result is None or result.returncode:
        return []

    fields = result.stdout.split(b"\0")
    commits: list[Commit] = []
    for index in range(0, len(fields) - 5, 6):
        sha_b, email_b, date_b, subject_b, body_b, parents_b = fields[index : index + 6]
        if not sha_b:
            continue
        try:
            authored_at = datetime.fromisoformat(decode(date_b))
        except ValueError:
            continue
        if authored_at.tzinfo is None:
            continue
        if decode(email_b).strip().casefold() != author_email:
            continue
        if authored_at.astimezone(timezone.utc) < since.astimezone(timezone.utc):
            continue
        commits.append(
            Commit(
                sha=decode(sha_b).strip(),
                email=decode(email_b).strip(),
                authored_at=authored_at,
                subject=decode(subject_b).strip().replace("\r", " "),
                body=decode(body_b).strip(),
                parents=decode(parents_b).strip(),
            )
        )
    return commits


def has_uncommitted_changes(repo: Repo) -> bool:
    result = run(["git", "status", "--porcelain"], cwd=repo.path, timeout=5)
    return bool(result and result.returncode == 0 and result.stdout.strip())


def gh_pull_requests(repo: Repo) -> list[dict[str, Any]]:
    if shutil.which("gh") is None:
        return []
    result = run(
        ["gh", "pr", "list", "--state", "open", "--limit", "100", "--json", "number,title,labels,url"],
        cwd=repo.path,
        timeout=1.5,
    )
    if result is None or result.returncode:
        return []
    try:
        data = json.loads(result.stdout)
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, UnicodeDecodeError):
        return []


def format_subject(subject: str, repo: Repo) -> str:
    """Link conventional (#123) references when the Git remote is recognized."""
    if not repo.pr_base_url:
        return subject

    def replace(match: re.Match[str]) -> str:
        number = match.group(1)
        return f"[#{number}]({repo.pr_base_url}/{number})"

    return PR_RE.sub(replace, subject)


def state_path(root: Path) -> Path:
    return root / ".standup-state.json"


def load_state(path: Path) -> dict[str, list[str]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                str(key): [str(item) for item in value if isinstance(item, str)]
                for key, value in data.items()
                if isinstance(value, list)
            }
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def save_state(path: Path, state: dict[str, list[str]]) -> None:
    import tempfile

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".standup-state-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(state, file, indent=2, sort_keys=True)
            file.write("\n")
        os.replace(temporary, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(temporary)


def markdown_escape(text: str) -> str:
    return text.replace("\n", " ").replace("\r", " ").strip()


def render_markdown(sections: dict[str, list[Item]]) -> str:
    lines: list[str] = []
    for heading in ("Done", "In progress", "Blocked"):
        lines.append(f"## {heading}")
        lines.extend(f"- {item.text}" if not item.url else f"- [{item.text}]({item.url})" for item in sections[heading])
    return "\n".join(lines)


def render_text(sections: dict[str, list[Item]]) -> str:
    lines: list[str] = []
    for heading in ("Done", "In progress", "Blocked"):
        lines.append(heading)
        lines.extend(f"- {item.text}" for item in sections[heading])
    return "\n".join(lines)


def render_json(sections: dict[str, list[Item]]) -> str:
    return json.dumps(
        {heading: [asdict(item) for item in items] for heading, items in sections.items()}, indent=2, ensure_ascii=False
    )


def main() -> int:
    import concurrent.futures

    parser = argparse.ArgumentParser(
        prog="standup", description="Summarize your recent work across local Git repositories."
    )
    parser.add_argument(
        "roots", nargs="*", type=Path, metavar="ROOT", help="Directories to search (default: current directory)."
    )
    parser.add_argument(
        "--root", type=Path, default=Path.cwd(), help="Directory to search (default: current directory)."
    )
    parser.add_argument("--since", help="Start time, e.g. 'yesterday', 'yesterday 18:00', or '9am'.")
    parser.add_argument("--window", help="Time window, e.g. 24h or 90m. Mutually exclusive with --since.")
    parser.add_argument("--author", help="Author email to match (defaults to git user.email).")
    parser.add_argument("--max-depth", type=int, default=5, help="Maximum directory depth below root (default: 5).")
    parser.add_argument("--format", choices=("markdown", "text", "json"), default="markdown")
    parser.add_argument(
        "--redact-paths", action="store_true", help="Use generic repo labels instead of repository directory names."
    )
    parser.add_argument("--no-gh", action="store_true", help="Do not query gh for open pull requests.")
    parser.add_argument(
        "--no-state", action="store_true", help="Do not suppress commits reported by earlier runs or update state."
    )
    args = parser.parse_args()

    if args.max_depth < 0:
        parser.error("--max-depth must be zero or greater")
    if args.since and args.window:
        parser.error("--since and --window cannot be used together")

    roots = [r.expanduser().resolve() for r in (args.roots or [args.root])]
    for root in roots:
        if not root.is_dir():
            parser.error(f"--root is not a directory: {root}")

    now = datetime.now().astimezone()
    try:
        since = (
            now - parse_window(args.window)
            if args.window
            else (
                parse_datetime(args.since, now.tzinfo, now)
                if args.since
                else datetime.combine(now.date(), time.min, tzinfo=now.tzinfo)
            )
        )
    except ValueError as exc:
        parser.error(str(exc))

    author_email = get_identity(args.author)
    if not author_email:
        parser.error("Could not determine an author email; set git user.email or pass --author EMAIL.")

    repos = []
    _seen_repos: set[str] = set()
    for root in roots:
        for repo in discover_repos(root, args.max_depth):
            if repo.common_dir not in _seen_repos:
                _seen_repos.add(repo.common_dir)
                repos.append(repo)
    state_root = roots[0]
    prior_state = {} if args.no_state else load_state(state_path(state_root))
    sections: dict[str, list[Item]] = {"Done": [], "In progress": [], "Blocked": []}
    updated_state = dict(prior_state)

    if args.redact_paths:
        labels = {repo.common_dir: f"repo-{i + 1}" for i, repo in enumerate(repos)}

    def inspect(repo: Repo) -> tuple[Repo, list[Commit], bool, list[dict[str, Any]]]:
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
            commits_future = executor.submit(read_commits, repo, since, author_email)
            dirty_future = executor.submit(has_uncommitted_changes, repo)
            prs_future = executor.submit(gh_pull_requests, repo) if not args.no_gh else None
            commits = commits_future.result()
            dirty = dirty_future.result()
            prs = prs_future.result() if prs_future else []
        return repo, commits, dirty, prs

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(16, max(1, len(repos)))) as executor:
        inspected = list(executor.map(inspect, repos))

    for repo, commits, dirty, prs in inspected:
        repo_label = labels[repo.common_dir] if args.redact_paths else repo.name
        key = hashlib.sha256(repo.common_dir.encode("utf-8", errors="replace")).hexdigest()
        already_reported = set() if args.no_state else set(prior_state.get(key, []))
        fresh = [commit for commit in commits if commit.sha not in already_reported]

        blocked_commits = [commit for commit in fresh if TRAILER_RE.search(commit.body)]
        wip_commits = [commit for commit in fresh if commit not in blocked_commits and WIP_RE.search(commit.subject)]
        done_commits = [commit for commit in fresh if commit not in blocked_commits and commit not in wip_commits]

        for commit in done_commits:
            subject = markdown_escape(format_subject(commit.subject, repo))
            sections["Done"].append(Item(f"{repo_label}: {subject}"))

        for commit in blocked_commits:
            trailer = TRAILER_RE.search(commit.body)
            detail = markdown_escape(trailer.group(1)) if trailer else ""
            subject = markdown_escape(format_subject(commit.subject, repo))
            suffix = f"  [Blocked-by: {detail}]" if detail else ""
            sections["Blocked"].append(Item(f"{repo_label}: {subject}{suffix}"))

        if wip_commits or dirty:
            subject = (
                markdown_escape(format_subject(wip_commits[-1].subject, repo)) if wip_commits else "uncommitted changes"
            )
            details: list[str] = []
            if wip_commits:
                details.append(f"{len(wip_commits)} commit" + ("s" if len(wip_commits) != 1 else ""))
            if dirty:
                details.append("uncommitted changes")
            suffix = f"  [{', '.join(details)}]" if details else ""
            sections["In progress"].append(Item(f"{repo_label}: {subject}{suffix}"))

        for pull_request in prs:
            labels_for_pr = {
                str(label.get("name", "")).casefold()
                for label in pull_request.get("labels", [])
                if isinstance(label, dict)
            }
            if not ({"blocked", "waiting-for-review"} & labels_for_pr):
                continue

            number = str(pull_request.get("number", ""))
            title = markdown_escape(str(pull_request.get("title", "pull request")))
            url = pull_request.get("url")
            if args.redact_paths:
                text = f"{repo_label}: PR #{number} {title}".strip()
            elif number and repo.pr_base_url:
                text = f"{repo_label}: PR [#{number}]({repo.pr_base_url}/{number}) {title}"
            else:
                text = f"{repo_label}: PR #{number} {title}".strip()

            destination = "Blocked" if "blocked" in labels_for_pr else "In progress"
            sections[destination].append(Item(text, url if args.format == "json" and isinstance(url, str) else None))

        if not args.no_state:
            # Remember all commits in the selected window, including ones already
            # reported. Keep the state bounded and entirely local.
            hashes = list(dict.fromkeys(already_reported | {commit.sha for commit in commits}))
            updated_state[key] = hashes[-5000:]

    if args.format == "json":
        output = render_json(sections)
    elif args.format == "text":
        output = render_text(sections)
    else:
        output = render_markdown(sections)

    print(output)

    if not args.no_state:
        save_state(state_path(state_root), updated_state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
