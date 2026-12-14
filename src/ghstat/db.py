from __future__ import annotations

import json
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from ghstat.events import Event, EventType
from ghstat.normalize import ChangedFile, Commit, PullRequest, PullRequestRecord, Review

DEFAULT_DB_PATH = Path.home() / ".local" / "share" / "ghstat" / "ghstat.duckdb"

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS repos (
        repo TEXT PRIMARY KEY, default_branch TEXT NOT NULL, synced_at TIMESTAMP)""",
    "ALTER TABLE repos ADD COLUMN IF NOT EXISTS covered_from TIMESTAMP",
    """CREATE TABLE IF NOT EXISTS pull_requests (
        repo TEXT NOT NULL, number INTEGER NOT NULL, title TEXT, url TEXT, author TEXT, author_type TEXT,
        base_ref TEXT, stacked BOOLEAN, state TEXT, is_draft BOOLEAN, created_at TIMESTAMP,
        updated_at TIMESTAMP, merged_at TIMESTAMP, closed_at TIMESTAMP, PRIMARY KEY (repo, number))""",
    "ALTER TABLE pull_requests ADD COLUMN IF NOT EXISTS head_ref TEXT",
    """CREATE TABLE IF NOT EXISTS events (
        repo TEXT NOT NULL, number INTEGER NOT NULL, seq INTEGER NOT NULL, type TEXT NOT NULL,
        occurred_at TIMESTAMP NOT NULL, actor TEXT)""",
    """CREATE TABLE IF NOT EXISTS reviews (
        repo TEXT NOT NULL, number INTEGER NOT NULL, author TEXT, author_is_bot BOOLEAN, state TEXT,
        submitted_at TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS files (
        repo TEXT NOT NULL, number INTEGER NOT NULL, path TEXT, additions INTEGER, deletions INTEGER)""",
    """CREATE TABLE IF NOT EXISTS commits (
        repo TEXT NOT NULL, number INTEGER NOT NULL, oid TEXT, authored_at TIMESTAMP, committed_at TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS raw_prs (
        repo TEXT NOT NULL, number INTEGER NOT NULL, payload JSON, PRIMARY KEY (repo, number))""",
    """CREATE TABLE IF NOT EXISTS team_members (
        team TEXT NOT NULL, login TEXT NOT NULL, PRIMARY KEY (team, login))""",
)
PR_TABLES = ("pull_requests", "events", "reviews", "files", "commits", "raw_prs")


class DatabaseError(Exception):
    pass


def open_write(path: Path) -> duckdb.DuckDBPyConnection:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        connection = duckdb.connect(str(path))
    except duckdb.IOException as error:
        raise DatabaseError(f"cannot open {path} for writing, another ghstat process holds it: {error}") from error
    for statement in SCHEMA:
        connection.execute(statement)
    return connection


def open_read(
    path: Path,
    *,
    timeout: float = 120.0,
    sleep: Callable[[float], None] = time.sleep,
) -> duckdb.DuckDBPyConnection:
    if not path.exists():
        raise DatabaseError(f"no database at {path}: run `ghstat sync` first")
    delay, waited = 0.1, 0.0
    while True:
        try:
            return duckdb.connect(str(path), read_only=True)
        except duckdb.IOException as error:
            if "lock" not in str(error).lower():
                raise DatabaseError(f"cannot open {path}: {error}") from error
            if waited >= timeout:
                raise DatabaseError(
                    f"{path} is locked by a running `ghstat sync`; try again when it finishes"
                ) from error
        sleep(delay)
        waited += delay
        delay = min(delay * 2, 2.0)


def upsert_prs(
    connection: duckdb.DuckDBPyConnection, items: Sequence[tuple[PullRequestRecord, dict[str, Any]]]
) -> None:
    connection.begin()
    try:
        for record, _ in items:
            for table in PR_TABLES:
                connection.execute(
                    f"DELETE FROM {table} WHERE repo = ? AND number = ?", [record.pr.repo, record.pr.number]
                )
        _insert(connection, "pull_requests", 15, [_pr_row(record.pr) for record, _ in items])
        _insert(
            connection,
            "events",
            6,
            [
                (r.pr.repo, r.pr.number, seq, e.type.value, _db_time(e.at), e.actor)
                for r, _ in items
                for seq, e in enumerate(r.events)
            ],
        )
        _insert(
            connection,
            "reviews",
            6,
            [
                (r.pr.repo, r.pr.number, v.author, v.author_is_bot, v.state, _db_time(v.submitted_at))
                for r, _ in items
                for v in r.reviews
            ],
        )
        _insert(
            connection,
            "files",
            5,
            [(r.pr.repo, r.pr.number, f.path, f.additions, f.deletions) for r, _ in items for f in r.files],
        )
        _insert(
            connection,
            "commits",
            5,
            [
                (r.pr.repo, r.pr.number, c.oid, _db_time(c.authored_at), _db_time(c.committed_at))
                for r, _ in items
                for c in r.commits
            ],
        )
        _insert(connection, "raw_prs", 3, [(r.pr.repo, r.pr.number, json.dumps(raw)) for r, raw in items])
    except BaseException:
        connection.rollback()
        raise
    connection.commit()


def mark_synced(
    connection: duckdb.DuckDBPyConnection, repo: str, default_branch: str, synced_at: datetime, cutoff: datetime
) -> None:
    row = connection.execute("SELECT synced_at, covered_from FROM repos WHERE repo = ?", [repo]).fetchone()
    contiguous = row is not None and row[0] is not None and row[1] is not None and cutoff <= _utc(row[0])
    covered_from = min(_utc(row[1]), cutoff) if contiguous else cutoff
    connection.execute(
        "INSERT OR REPLACE INTO repos (repo, default_branch, synced_at, covered_from) VALUES (?, ?, ?, ?)",
        [repo, default_branch, _db_time(synced_at), _db_time(covered_from)],
    )


def stored_updates(
    connection: duckdb.DuckDBPyConnection, repo: str, with_branch_only: bool = False
) -> dict[int, datetime]:
    """When each stored pull request was last updated. With with_branch_only, those stored without a branch name
    are left out, so a sync fetches them again."""
    branch = " AND head_ref IS NOT NULL" if with_branch_only else ""
    rows = connection.execute(
        f"SELECT number, updated_at FROM pull_requests WHERE repo = ?{branch}", [repo]
    ).fetchall()
    return {number: _utc(updated_at) for number, updated_at in rows}


def covered_from(connection: duckdb.DuckDBPyConnection, repos: Sequence[str]) -> dict[str, datetime | None]:
    if not _has_column(connection, "repos", "covered_from"):
        return {repo: None for repo in repos}
    query = "SELECT repo, covered_from FROM repos WHERE list_contains(?, repo)"
    rows = dict(connection.execute(query, [list(repos)]).fetchall())
    return {repo: _utc(rows[repo]) if rows.get(repo) else None for repo in repos}


def _has_column(connection: duckdb.DuckDBPyConnection, table: str, column: str) -> bool:
    """False in a database last written by a version without the column: readers cannot add it."""
    query = "SELECT count(*) FROM duckdb_columns() WHERE table_name = ? AND column_name = ?"
    return bool(connection.execute(query, [table, column]).fetchone()[0])


def last_synced(connection: duckdb.DuckDBPyConnection, repo: str) -> datetime | None:
    row = connection.execute("SELECT synced_at FROM repos WHERE repo = ?", [repo]).fetchone()
    return _utc(row[0]) if row else None


def replace_team_members(connection: duckdb.DuckDBPyConnection, team: str, logins: Iterable[str]) -> None:
    connection.begin()
    connection.execute("DELETE FROM team_members WHERE team = ?", [team])
    _insert(connection, "team_members", 2, [(team, login.lower()) for login in sorted(set(logins))])
    connection.commit()


def team_members(connection: duckdb.DuckDBPyConnection, team: str) -> frozenset[str] | None:
    rows = connection.execute("SELECT login FROM team_members WHERE team = ?", [team]).fetchall()
    return frozenset(login for (login,) in rows) if rows else None


def synced_repos(connection: duckdb.DuckDBPyConnection) -> dict[str, datetime | None]:
    rows = connection.execute("SELECT repo, synced_at FROM repos ORDER BY repo").fetchall()
    return {repo: _utc(synced_at) for repo, synced_at in rows}


def load_records(connection: duckdb.DuckDBPyConnection, repos: Sequence[str]) -> list[PullRequestRecord]:
    repo_list = list(repos)
    events = _grouped(
        connection,
        "SELECT repo, number, type, occurred_at, actor FROM events WHERE list_contains(?, repo) ORDER BY seq",
        repo_list,
        lambda row: Event(EventType(row[2]), _utc(row[3]), row[4]),
    )
    reviews = _grouped(
        connection,
        "SELECT repo, number, author, author_is_bot, state, submitted_at FROM reviews WHERE list_contains(?, repo)",
        repo_list,
        lambda row: Review(row[2], row[3], row[4], _utc(row[5])),
    )
    files = _grouped(
        connection,
        "SELECT repo, number, path, additions, deletions FROM files WHERE list_contains(?, repo)",
        repo_list,
        lambda row: ChangedFile(row[2], row[3], row[4]),
    )
    commits = _grouped(
        connection,
        "SELECT repo, number, oid, authored_at, committed_at FROM commits WHERE list_contains(?, repo)",
        repo_list,
        lambda row: Commit(row[2], _utc(row[3]), _utc(row[4])),
    )
    head_ref = "head_ref" if _has_column(connection, "pull_requests", "head_ref") else "NULL"
    rows = connection.execute(
        "SELECT repo, number, title, url, author, author_type, base_ref, stacked, state, is_draft, created_at, "
        f"updated_at, merged_at, closed_at, {head_ref} FROM pull_requests WHERE list_contains(?, repo) "
        "ORDER BY repo, number",
        [repo_list],
    ).fetchall()
    records = []
    for row in rows:
        key = (row[0], row[1])
        pr = PullRequest(*row[:10], *(_utc(value) for value in row[10:14]), row[14])
        records.append(
            PullRequestRecord(
                pr=pr,
                events=tuple(events[key]),
                reviews=tuple(reviews[key]),
                files=tuple(files[key]),
                commits=tuple(commits[key]),
            )
        )
    return records


def _grouped(
    connection: duckdb.DuckDBPyConnection, sql: str, repos: list[str], build: Callable[[tuple], Any]
) -> dict[tuple[str, int], list[Any]]:
    grouped: dict[tuple[str, int], list[Any]] = defaultdict(list)
    for row in connection.execute(sql, [repos]).fetchall():
        grouped[(row[0], row[1])].append(build(row))
    return grouped


def _insert(connection: duckdb.DuckDBPyConnection, table: str, width: int, rows: list[tuple]) -> None:
    if rows:
        placeholders = ", ".join("?" * width)
        connection.executemany(f"INSERT INTO {table} VALUES ({placeholders})", rows)


def _pr_row(pr: PullRequest) -> tuple:
    return (
        pr.repo,
        pr.number,
        pr.title,
        pr.url,
        pr.author,
        pr.author_type,
        pr.base_ref,
        pr.stacked,
        pr.state,
        pr.is_draft,
        _db_time(pr.created_at),
        _db_time(pr.updated_at),
        _db_time(pr.merged_at),
        _db_time(pr.closed_at),
        pr.head_ref,
    )


def _db_time(value: datetime | None) -> datetime | None:
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value is not None else None


def _utc(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=timezone.utc) if value is not None else None
