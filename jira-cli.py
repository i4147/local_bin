#!/data/data/com.termux/files/usr/bin/env python
"""
A lightweight, SQLite-backed Jira CLI.

"""

from __future__ import annotations
import argparse
import base64
from datetime import datetime, timedelta, timezone
import getpass
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
import uuid

import keyring


SERVICE_NAME = "jira-cli"
FIELDS = "summary,status,assignee,project,updated,description,comment"


class JiraError(Exception):
    """An expected configuration, network, or Jira API error."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def adf_to_text(value: Any) -> str:
    """Convert Jira's Atlassian Document Format into readable plain text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(adf_to_text(item) for item in value)
    if not isinstance(value, dict):
        return ""

    node_type = value.get("type")
    if node_type == "text":
        return str(value.get("text", ""))
    if node_type == "mention":
        return str(value.get("attrs", {}).get("text", "@user"))
    if node_type == "hardBreak":
        return "\n"

    content = value.get("content", [])
    text = "".join(adf_to_text(item) for item in content)

    if node_type in {"paragraph", "heading", "blockquote", "listItem"}:
        return text + "\n"
    if node_type in {"tableCell", "tableHeader"}:
        return text.strip() + "\t"
    if node_type == "tableRow":
        return text.rstrip("\t") + "\n"
    if node_type in {"bulletList", "orderedList"}:
        return text
    if node_type == "codeBlock":
        return text.rstrip("\n") + "\n"
    return text


def plain_text_to_adf(text: str) -> dict[str, Any]:
    """Build a minimal ADF document for a Jira comment."""
    paragraphs = []
    for line in text.splitlines() or [""]:
        paragraphs.append({"type": "paragraph", "content": [{"type": "text", "text": line}] if line else []})
    return {"type": "doc", "version": 1, "content": paragraphs}


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS issues (
                key TEXT PRIMARY KEY,
                project TEXT,
                summary TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT '',
                assignee TEXT NOT NULL DEFAULT '',
                updated TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                raw_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS comments (
                id TEXT PRIMARY KEY,
                issue_key TEXT NOT NULL,
                body TEXT NOT NULL,
                updated TEXT NOT NULL DEFAULT '',
                raw_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS comments_issue_key
                ON comments(issue_key);
            CREATE TABLE IF NOT EXISTS watermarks (
                jql TEXT PRIMARY KEY,
                synced_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                issue_key TEXT NOT NULL,
                kind TEXT NOT NULL,
                payload TEXT NOT NULL,
                request_id TEXT NOT NULL UNIQUE,
                queued_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                error TEXT
            );
        """)
        self.fts = False
        try:
            self.db.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS issue_fts
                USING fts5(key UNINDEXED, summary, description)
            """)
            self.db.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS comment_fts
                USING fts5(issue_key UNINDEXED, body)
            """)
            self.fts = True
        except sqlite3.OperationalError:
            # SQLite builds without FTS5 still support LIKE-based grep.
            pass
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def setting(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def set_setting(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (key, value))
        self.db.commit()

    def upsert_issue(self, issue: dict[str, Any]) -> None:
        key = issue.get("key")
        fields = issue.get("fields") or {}
        if not key:
            return

        project = (fields.get("project") or {}).get("key", "")
        summary = fields.get("summary") or ""
        status = (fields.get("status") or {}).get("name", "")
        assignee_obj = fields.get("assignee") or {}
        assignee = assignee_obj.get("displayName") or assignee_obj.get("name", "")
        updated = fields.get("updated") or ""
        description = adf_to_text(fields.get("description")).strip()
        raw = json.dumps(issue, ensure_ascii=False)

        with self.db:
            self.db.execute(
                """
                INSERT INTO issues
                    (key, project, summary, status, assignee, updated,
                     description, raw_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    project=excluded.project,
                    summary=excluded.summary,
                    status=excluded.status,
                    assignee=excluded.assignee,
                    updated=excluded.updated,
                    description=excluded.description,
                    raw_json=excluded.raw_json
            """,
                (key, project, summary, status, assignee, updated, description, raw),
            )
            if self.fts:
                self.db.execute("DELETE FROM issue_fts WHERE key=?", (key,))
                self.db.execute(
                    "INSERT INTO issue_fts(key,summary,description) VALUES(?,?,?)", (key, summary, description)
                )

        comment_field = fields.get("comment") or {}
        for comment in comment_field.get("comments", []):
            self.upsert_comment(key, comment)

    def upsert_comment(self, issue_key: str, comment: dict[str, Any]) -> None:
        comment_id = str(comment.get("id") or "")
        if not comment_id:
            return
        body = adf_to_text(comment.get("body")).strip()
        updated = comment.get("updated") or comment.get("created") or ""
        raw = json.dumps(comment, ensure_ascii=False)
        with self.db:
            self.db.execute(
                """
                INSERT INTO comments(id,issue_key,body,updated,raw_json)
                VALUES(?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    issue_key=excluded.issue_key,
                    body=excluded.body,
                    updated=excluded.updated,
                    raw_json=excluded.raw_json
            """,
                (comment_id, issue_key, body, updated, raw),
            )
            if self.fts:
                self.db.execute(
                    "DELETE FROM comment_fts WHERE rowid IN (SELECT rowid FROM comment_fts WHERE issue_key=?)",
                    (issue_key,),
                )
                rows = self.db.execute("SELECT body FROM comments WHERE issue_key=?", (issue_key,)).fetchall()
                self.db.executemany(
                    "INSERT INTO comment_fts(issue_key,body) VALUES(?,?)", [(issue_key, row["body"]) for row in rows]
                )

    def cached_issue(self, key: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM issues WHERE key=?", (key.upper(),)).fetchone()

    def list_issues(
        self, limit: int, project: str | None, status: str | None, assignee: str | None
    ) -> list[sqlite3.Row]:
        sql = "SELECT * FROM issues WHERE 1=1"
        params: list[Any] = []
        if project:
            sql += " AND project=?"
            params.append(project.upper())
        if status:
            sql += " AND lower(status)=lower(?)"
            params.append(status)
        if assignee:
            sql += " AND lower(assignee) LIKE lower(?)"
            params.append(f"%{assignee}%")
        sql += " ORDER BY updated DESC LIMIT ?"
        params.append(limit)
        return self.db.execute(sql, params).fetchall()

    def grep(self, query: str, limit: int) -> list[dict[str, str]]:
        if self.fts:
            phrase = '"' + query.replace('"', '""') + '"'
            try:
                issues = self.db.execute(
                    """
                    SELECT i.key, i.summary, snippet(issue_fts, 2, '', '', '…', 18) AS match
                    FROM issue_fts JOIN issues i ON i.key=issue_fts.key
                    WHERE issue_fts MATCH ? LIMIT ?
                """,
                    (phrase, limit),
                ).fetchall()
                comments = self.db.execute(
                    """
                    SELECT issue_key AS key, '' AS summary,
                           snippet(comment_fts, 1, '', '', '…', 18) AS match
                    FROM comment_fts WHERE comment_fts MATCH ? LIMIT ?
                """,
                    (phrase, limit),
                ).fetchall()
                return [dict(row) for row in (*issues, *comments)]
            except sqlite3.OperationalError:
                pass

        pattern = f"%{query}%"
        issues = self.db.execute(
            """
            SELECT key, summary, substr(description,1,160) AS match
            FROM issues
            WHERE summary LIKE ? OR description LIKE ?
            LIMIT ?
        """,
            (pattern, pattern, limit),
        ).fetchall()
        comments = self.db.execute(
            """
            SELECT issue_key AS key, '' AS summary, substr(body,1,160) AS match
            FROM comments WHERE body LIKE ? LIMIT ?
        """,
            (pattern, limit),
        ).fetchall()
        return [dict(row) for row in (*issues, *comments)]


class JiraClient:
    def __init__(self, store: Store):
        self.store = store
        self.base_url = (store.setting("url") or "").rstrip("/")
        self.email = store.setting("email") or ""
        self.version = store.setting("api_version") or ""
        if not self.base_url or not self.version:
            msg = "Not logged in. Run: jira login --url URL --email EMAIL"
            raise JiraError(msg)

        try:
            pass
        except ImportError as exc:
            msg = "The keyring package is required for credentials: python -m pip install keyring"
            raise JiraError(msg) from exc

        account = self.email or "default"
        self.token = keyring.get_password(SERVICE_NAME, f"{self.base_url}|{account}")
        if not self.token:
            msg = "No API token found in the OS keyring. Run jira login."
            raise JiraError(msg)

    def request(
        self, method: str, path: str, *, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        url = f"{self.base_url}/rest/api/{self.version}/{path.lstrip('/')}"
        if params:
            url += "?" + urllib.parse.urlencode(params, doseq=True)

        user = self.email or "jira"
        credentials = base64.b64encode(f"{user}:{self.token}".encode("utf-8")).decode("ascii")
        headers = {
            "Authorization": f"Basic {credentials}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "jira-cli/0.1",
        }
        data = json.dumps(body).encode("utf-8") if body is not None else None
        retryable_read = method.upper() in {"GET", "HEAD"}

        for attempt in range(5):
            request = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    content = response.read()
                    return json.loads(content) if content else {}
            except urllib.error.HTTPError as exc:
                content = exc.read().decode("utf-8", "replace")
                if (exc.code == 429 or (retryable_read and 500 <= exc.code < 600)) and attempt < 4:
                    retry_after = exc.headers.get("Retry-After", "")
                    try:
                        delay = min(60.0, max(0.0, float(retry_after)))
                    except ValueError:
                        delay = min(30.0, 2**attempt)
                    time.sleep(delay)
                    continue
                detail = content[:1000]
                raise JiraError(
                    f"Jira API returned HTTP {exc.code} for {method} {path}" + (f": {detail}" if detail else "")
                ) from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                if retryable_read and attempt < 4:
                    time.sleep(min(30.0, 2**attempt))
                    continue
                msg = f"Network error for {method} {path}: {exc}"
                raise JiraError(msg) from exc
            except json.JSONDecodeError as exc:
                msg = f"Jira returned invalid JSON for {path}"
                raise JiraError(msg) from exc

        msg = f"Request failed after retries: {method} {path}"
        raise JiraError(msg)

    def issue(self, key: str) -> dict[str, Any]:
        return self.request("GET", f"issue/{urllib.parse.quote(key)}", params={"fields": FIELDS})

    def search_page(self, jql: str, token: str | None, start_at: int) -> dict[str, Any]:
        fields = FIELDS.split(",")
        if self.version == "3":
            body: dict[str, Any] = {"jql": jql, "maxResults": 100, "fields": fields}
            if token:
                body["nextPageToken"] = token
            return self.request("POST", "search/jql", body=body)

        return self.request(
            "GET", "search", params={"jql": jql, "startAt": start_at, "maxResults": 100, "fields": fields}
        )

    def comments(self, key: str) -> list[dict[str, Any]]:
        comments: list[dict[str, Any]] = []
        start_at = 0
        while True:
            page = self.request(
                "GET", f"issue/{urllib.parse.quote(key)}/comment", params={"startAt": start_at, "maxResults": 100}
            )
            batch = page.get("comments", [])
            comments.extend(batch)
            start_at += len(batch)
            total = int(page.get("total", start_at))
            if not batch or start_at >= total:
                return comments

    def add_comment(self, key: str, text: str, request_id: str) -> None:
        marker = f"[jira-cli-request:{request_id}]"
        for comment in self.comments(key):
            if marker in adf_to_text(comment.get("body")):
                return

        body_text = f"{text}\n\n{marker}"
        body: dict[str, Any] = {"body": plain_text_to_adf(body_text) if self.version == "3" else body_text}
        self.request("POST", f"issue/{urllib.parse.quote(key)}/comment", body=body)


def keyring_module():
    try:
        return keyring
    except ImportError as exc:
        msg = "The keyring package is required for login: python -m pip install keyring"
        raise JiraError(msg) from exc


def login(store: Store, url: str, email: str) -> None:
    url = url.strip().rstrip("/")
    if not url.startswith(("https://", "http://")):
        msg = "URL must start with https:// or http://"
        raise JiraError(msg)
    email = email.strip()
    token = getpass.getpass("Jira API token/password: ")
    if not token:
        msg = "Credential cannot be empty."
        raise JiraError(msg)

    version = None
    for candidate in ("3", "2"):
        try:
            probe = JiraClient.__new__(JiraClient)
            probe.store = store
            probe.base_url = url
            probe.email = email
            probe.version = candidate
            probe.token = token
            probe.request("GET", "myself")
            version = candidate
            break
        except JiraError:
            continue

    if not version:
        msg = "Could not authenticate using Jira REST API v3 or v2."
        raise JiraError(msg)

    keyring = keyring_module()
    keyring.set_password(SERVICE_NAME, f"{url}|{email or 'default'}", token)
    store.set_setting("url", url)
    store.set_setting("email", email)
    store.set_setting("api_version", version)
    print(f"Connected to Jira {'Cloud (REST v3)' if version == '3' else 'Server/Data Center (REST v2)'}.")


def sync(store: Store, client: JiraClient, jql: str) -> int:
    started = utc_now()
    row = store.db.execute("SELECT synced_at FROM watermarks WHERE jql=?", (jql,)).fetchone()
    query = jql
    if row:
        prior = datetime.fromisoformat(row["synced_at"])
        since = prior - timedelta(minutes=5)
        since_text = since.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M")
        query = f'({jql}) AND updated >= "{since_text}" ORDER BY updated ASC'

    count = 0
    token: str | None = None
    start_at = 0
    while True:
        page = client.search_page(query, token, start_at)
        issues = page.get("issues", [])
        for issue in issues:
            store.upsert_issue(issue)
        count += len(issues)

        if client.version == "3":
            token = page.get("nextPageToken")
            if not token or page.get("isLast") is True:
                break
        else:
            start_at += len(issues)
            if not issues or start_at >= int(page.get("total", start_at)):
                break

    with store.db:
        store.db.execute("INSERT OR REPLACE INTO watermarks(jql,synced_at) VALUES(?,?)", (jql, timestamp(started)))
    return count


def print_issues(rows: list[sqlite3.Row], output_format: str) -> None:
    items = [dict(row) for row in rows]
    if output_format == "json":
        print(json.dumps(items, ensure_ascii=False, indent=2))
    elif output_format == "md":
        print("| Key | Status | Summary | Assignee | Updated |")
        print("| --- | --- | --- | --- | --- |")
        for item in items:
            cells = [
                str(item.get(k) or "").replace("|", "\\|").replace("\n", " ")
                for k in ("key", "status", "summary", "assignee", "updated")
            ]
            print("| " + " | ".join(cells) + " |")
    else:
        for item in items:
            print(f"{item['key']:<14} {item['status']:<18} {item['summary']}  ({item['assignee']})")


def push_queue(store: Store, client: JiraClient) -> tuple[int, int]:
    rows = store.db.execute("SELECT * FROM queue WHERE status='pending' ORDER BY id").fetchall()
    succeeded = failed = 0
    for row in rows:
        try:
            if row["kind"] != "comment":
                msg = f"Unsupported queued action: {row['kind']}"
                raise JiraError(msg)
            payload = json.loads(row["payload"])
            client.add_comment(row["issue_key"], payload["text"], row["request_id"])
            with store.db:
                store.db.execute("UPDATE queue SET status='done',error=NULL WHERE id=?", (row["id"],))
            succeeded += 1
        except (JiraError, KeyError, json.JSONDecodeError) as exc:
            with store.db:
                store.db.execute("UPDATE queue SET error=? WHERE id=?", (str(exc)[:1000], row["id"]))
            print(f"{row['issue_key']}: {exc}", file=sys.stderr)
            failed += 1
    print(f"Queue: {succeeded} pushed, {failed} failed.")
    return succeeded, failed


def default_db_path() -> Path:
    override = os.environ.get("JIRA_CLI_DB")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".local" / "share" / "jira-cli" / "jira.sqlite3"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jira")
    parser.add_argument("--db", type=Path, default=default_db_path())
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("login", help="validate and securely save credentials")
    p.add_argument("--url", required=True)
    p.add_argument("--email", default="")

    p = sub.add_parser("sync", help="sync issues into the local cache")
    p.add_argument("--jql", default="ORDER BY updated DESC")
    p.add_argument("--push", action="store_true", help="push queued comments after syncing")

    p = sub.add_parser("ls", help="list cached issues")
    p.add_argument("--project")
    p.add_argument("--status")
    p.add_argument("--assignee")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--format", choices=("table", "json", "md"), default="table")

    p = sub.add_parser("show", help="show an issue from cache")
    p.add_argument("key")
    p.add_argument("--refresh", action="store_true")

    p = sub.add_parser("grep", help="search cached issue text and comments")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=50)

    p = sub.add_parser("comment", help="queue a comment for later delivery")
    p.add_argument("key")
    p.add_argument("text")

    sub.add_parser("push", help="send pending offline comments")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    store = Store(args.db)
    try:
        if args.command == "login":
            login(store, args.url, args.email)
            return 0

        if args.command == "ls":
            if args.limit < 1:
                msg = "--limit must be positive"
                raise JiraError(msg)
            rows = store.list_issues(args.limit, args.project, args.status, args.assignee)
            print_issues(rows, args.format)
            return 0

        if args.command == "grep":
            if args.limit < 1:
                msg = "--limit must be positive"
                raise JiraError(msg)
            for item in store.grep(args.query, args.limit):
                print(f"{item['key']:<14} {item['summary']}  {item['match']}")
            return 0

        if args.command == "comment":
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*-\d+", args.key):
                msg = "Invalid Jira issue key."
                raise JiraError(msg)
            request_id = str(uuid.uuid4())
            with store.db:
                store.db.execute(
                    """
                    INSERT INTO queue(issue_key,kind,payload,request_id,queued_at)
                    VALUES(?,?,?,?,?)
                """,
                    (
                        args.key.upper(),
                        "comment",
                        json.dumps({"text": args.text}, ensure_ascii=False),
                        request_id,
                        timestamp(utc_now()),
                    ),
                )
            print(f"Comment queued for {args.key.upper()} ({request_id}).")
            return 0

        client = JiraClient(store)

        if args.command == "sync":
            count = sync(store, client, args.jql)
            print(f"Synced {count} issues.")
            if args.push:
                _, failed = push_queue(store, client)
                return 1 if failed else 0
            return 0

        if args.command == "push":
            _, failed = push_queue(store, client)
            return 1 if failed else 0

        if args.command == "show":
            if args.refresh:
                store.upsert_issue(client.issue(args.key))
            row = store.cached_issue(args.key)
            if not row:
                msg = f"{args.key} is not cached; run sync or use show --refresh."
                raise JiraError(msg)
            print(json.dumps(json.loads(row["raw_json"]), ensure_ascii=False, indent=2))
            return 0

        msg = f"Unknown command: {args.command}"
        raise JiraError(msg)
    except (JiraError, sqlite3.Error, OSError) as exc:
        print(f"jira: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
