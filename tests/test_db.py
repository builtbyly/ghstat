import subprocess
import sys
import textwrap
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fake_github import load_repo_fixture

from ghstat import db
from ghstat.normalize import normalize

UTC = timezone.utc


def fixture_records(repo: str = "acme/api") -> list[tuple]:
    fixture = load_repo_fixture(repo.replace("/", "_"))
    items = []
    for node in fixture["pull_requests"]:
        for key, page in fixture["follow_ups"].get(node["id"], {}).items():
            node[key]["nodes"].extend(page["nodes"])
        items.append((normalize(node, repo, fixture["default_branch"]), node))
    return items


def table_counts(connection) -> dict[str, int]:
    tables = (*db.PR_TABLES, "repos", "team_members")
    return {table: connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in tables}


def test_upserting_the_same_pull_requests_twice_changes_nothing(tmp_path: Path) -> None:
    items = fixture_records()
    with closing(db.open_write(tmp_path / "x.duckdb")) as connection:
        db.upsert_prs(connection, items)
        first = table_counts(connection)
        before = db.load_records(connection, ["acme/api"])
        db.upsert_prs(connection, items)
        assert table_counts(connection) == first
        assert db.load_records(connection, ["acme/api"]) == before
    assert first["pull_requests"] == len(items)
    assert first["events"] == sum(len(record.events) for record, _ in items)


def test_upsert_replaces_every_row_of_an_updated_pull_request(tmp_path: Path) -> None:
    items = fixture_records()
    seven = next(raw for record, raw in items if record.pr.number == 7)
    with closing(db.open_write(tmp_path / "x.duckdb")) as connection:
        db.upsert_prs(connection, items)
        seven["state"], seven["mergedAt"], seven["closedAt"] = "MERGED", "2026-12-18T10:00:00Z", "2026-12-18T10:00:00Z"
        seven["files"]["nodes"] = [{"path": "src/metrics.py", "additions": 9, "deletions": 0}]
        db.upsert_prs(connection, [(normalize(seven, "acme/api", "main"), seven)])
        record = next(record for record in db.load_records(connection, ["acme/api"]) if record.pr.number == 7)
        raw_state = connection.execute("SELECT payload->>'state' FROM raw_prs WHERE number = 7").fetchall()
    assert [event.type.value for event in record.events] == ["first_commit", "opened", "ready_for_review", "merged"]
    assert [(file.path, file.additions) for file in record.files] == [("src/metrics.py", 9)]
    assert raw_state == [("MERGED",)]


def test_timestamps_round_trip_as_utc(tmp_path: Path) -> None:
    items = fixture_records()
    with closing(db.open_write(tmp_path / "x.duckdb")) as connection:
        db.upsert_prs(connection, items)
        db.mark_synced(
            connection, "acme/api", "main", datetime(2026, 12, 18, 17, tzinfo=UTC), datetime(2026, 9, 1, tzinfo=UTC)
        )
        loaded = {record.pr.number: record for record in db.load_records(connection, ["acme/api"])}
        assert db.last_synced(connection, "acme/api") == datetime(2026, 12, 18, 17, tzinfo=UTC)
    original = {record.pr.number: record for record, _ in items}
    assert loaded[1].pr.created_at == datetime(2026, 11, 30, 13, tzinfo=UTC)
    assert loaded[1].events == original[1].events
    assert loaded[1].commits == original[1].commits


def test_readers_wait_while_a_sync_holds_the_database(tmp_path: Path) -> None:
    path = tmp_path / "x.duckdb"
    db.open_write(path).close()
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            textwrap.dedent(
                f"""
                import duckdb, sys, time
                connection = duckdb.connect({str(path)!r})
                print("locked", flush=True)
                time.sleep(1.5)
                connection.close()
                """
            ),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "locked"
        with pytest.raises(db.DatabaseError, match="locked by a running"):
            db.open_read(path, timeout=0.2)
        with closing(db.open_read(path, timeout=20)) as connection:
            assert connection.execute("SELECT count(*) FROM pull_requests").fetchone() == (0,)
    finally:
        holder.wait(timeout=20)


def test_coverage_extends_across_contiguous_syncs_and_restarts_after_a_gap(tmp_path: Path) -> None:
    def day(month: int, number: int) -> datetime:
        return datetime(2026, month, number, tzinfo=UTC)

    with closing(db.open_write(tmp_path / "x.duckdb")) as connection:
        assert db.covered_from(connection, ["acme/api"]) == {"acme/api": None}
        db.mark_synced(connection, "acme/api", "main", day(9, 10), day(6, 1))
        db.mark_synced(connection, "acme/api", "main", day(10, 1), day(9, 10))
        assert db.covered_from(connection, ["acme/api"]) == {"acme/api": day(6, 1)}
        db.mark_synced(connection, "acme/api", "main", day(10, 2), day(1, 1))
        assert db.covered_from(connection, ["acme/api"]) == {"acme/api": day(1, 1)}
        db.mark_synced(connection, "acme/api", "main", day(12, 1), day(11, 1))
        assert db.covered_from(connection, ["acme/api"]) == {"acme/api": day(11, 1)}


def test_branch_names_round_trip(tmp_path: Path) -> None:
    with closing(db.open_write(tmp_path / "x.duckdb")) as connection:
        db.upsert_prs(connection, fixture_records())
        loaded = {record.pr.number: record.pr for record in db.load_records(connection, ["acme/api"])}
    assert loaded[3].head_ref == "carol/ABC-1-wire-handlers"
    assert loaded[3].merged_at == datetime(2026, 12, 10, 10, tzinfo=UTC)


def test_a_database_from_before_branch_names_still_loads(tmp_path: Path) -> None:
    path = tmp_path / "x.duckdb"
    with closing(db.open_write(path)) as connection:
        db.upsert_prs(connection, fixture_records())
        connection.execute("ALTER TABLE pull_requests DROP COLUMN head_ref")
    with closing(db.open_read(path)) as connection:
        loaded = {record.pr.number: record.pr for record in db.load_records(connection, ["acme/api"])}
    assert loaded[3].head_ref is None
    assert loaded[3].title == "Stacked: wire limiter into handlers"


def test_a_database_from_before_branch_names_gets_the_column_on_the_next_sync(tmp_path: Path) -> None:
    path = tmp_path / "x.duckdb"
    with closing(db.open_write(path)) as connection:
        db.upsert_prs(connection, fixture_records())
        connection.execute("ALTER TABLE pull_requests DROP COLUMN head_ref")
    with closing(db.open_write(path)) as connection:
        assert db.stored_updates(connection, "acme/api", with_branch_only=True) == {}
        assert len(db.stored_updates(connection, "acme/api")) == 10
        db.upsert_prs(connection, fixture_records())
        assert len(db.stored_updates(connection, "acme/api", with_branch_only=True)) == 10
