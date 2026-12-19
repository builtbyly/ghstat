import json
from datetime import timedelta, timezone

import pytest
from conftest import NOW, Workspace

from ghstat import cli

UTC = timezone.utc
ORIGINAL_CLIENT = cli.github_client


def counts(workspace: Workspace) -> dict[str, int]:
    import duckdb

    with duckdb.connect(str(workspace.database), read_only=True) as connection:
        tables = ("pull_requests", "events", "reviews", "files", "commits", "raw_prs", "team_members", "repos")
        return {table: connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in tables}


def test_resync_is_idempotent(workspace: Workspace) -> None:
    workspace.invoke("sync", "--since", "2025-12-01")
    first = counts(workspace)
    report = workspace.invoke("cycle-time", "--since", "2026-11-30", "--format", "json")
    workspace.invoke("sync", "--since", "2025-12-01")
    assert counts(workspace) == first
    assert workspace.invoke("cycle-time", "--since", "2026-11-30", "--format", "json") == report
    assert first["pull_requests"] == 12


def test_resync_does_not_fetch_details_of_unchanged_pull_requests(workspace: Workspace) -> None:
    workspace.invoke("sync", "--since", "2025-12-01")
    fetched_first = len(workspace.github.detail_ids)

    output = workspace.invoke("sync", "--since", "2025-12-01")

    assert fetched_first == 12
    assert len(workspace.github.detail_ids) == fetched_first
    assert "acme/api: up to date, 9 checked (" in output


def test_sync_skips_old_pull_requests_that_were_only_touched_in_the_window(workspace: Workspace) -> None:
    api = workspace.github.repos["acme/api"]
    stale = json.loads(json.dumps(next(node for node in api["pull_requests"] if node["number"] == 9)))
    stale.update(
        id="PR_api_old",
        number=99,
        createdAt="2024-03-01T10:00:00Z",
        mergedAt="2024-03-02T10:00:00Z",
        closedAt="2024-03-02T10:00:00Z",
        updatedAt="2026-11-15T10:00:00Z",
    )
    api["pull_requests"].append(stale)

    output = workspace.invoke("sync")

    assert "PR_api_old" not in workspace.github.detail_ids
    assert "acme/api: 9 fetched, 1 skipped of 10 updated since 2025-12-18 00:00 CET (" in output
    assert counts(workspace)["pull_requests"] == 12


def test_later_sync_fetches_only_pull_requests_updated_since_the_previous_sync(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace.invoke("sync")
    api = workspace.github.repos["acme/api"]
    seven = next(node for node in api["pull_requests"] if node["number"] == 7)
    seven.update(
        state="MERGED",
        updatedAt="2026-12-21T10:00:00Z",
        mergedAt="2026-12-21T10:00:00Z",
        closedAt="2026-12-21T10:00:00Z",
    )
    seven["reviews"]["nodes"] = [
        {"author": {"__typename": "User", "login": "bob"}, "state": "APPROVED", "submittedAt": "2026-12-21T09:00:00Z"}
    ]
    pages_before = workspace.github.pull_request_pages_requested("acme/api")
    monkeypatch.setattr(cli, "now", lambda: NOW + timedelta(days=3))

    output = workspace.invoke("sync")

    assert "acme/api: 1 fetched, 0 skipped of 1 updated since 2026-12-18 18:00 CET (" in output
    assert "acme/web: up to date (" in output
    assert workspace.github.pull_request_pages_requested("acme/api") == pages_before + 1
    rows = json.loads(workspace.invoke("prs", "--since", "2026-12-21", "--format", "json"))
    assert [(row["number"], row["state"], row["pickup"], row["merge"]) for row in rows] == [(7, "merged", 18.0, 1.0)]
    assert counts(workspace)["pull_requests"] == 12


def test_sync_without_gh_tells_the_user_to_log_in(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setattr(cli, "github_client", ORIGINAL_CLIENT)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert "gh auth login" in workspace.fail("sync")


def test_reports_default_to_the_synced_window_and_warn_beyond_it(workspace: Workspace) -> None:
    workspace.invoke("sync", "--since", "2026-11-01")

    default = workspace.runner.invoke(cli.app, ["cycle-time"])
    beyond = workspace.runner.invoke(cli.app, ["cycle-time", "--since", "2026-06-01"])

    assert default.exit_code == 0 and beyond.exit_code == 0
    assert "since 2026-11-01" in default.stdout
    assert "warning" not in default.stderr
    assert "--since 2026-06-01 is before the synced data, which starts 2026-11-01" in beyond.stderr
    assert "since 2026-11-01" in beyond.stdout
    assert "ghstat sync --since 2026-06-01" in beyond.stderr


TICKETS = "\n[tickets]\npattern = '[A-Z][A-Z0-9]+-[0-9]+'\n"


def forget_branch_names(workspace: Workspace) -> None:
    """Leave the database as an earlier ghstat, which stored no branch names, would have."""
    import duckdb

    with duckdb.connect(str(workspace.database)) as connection:
        connection.execute("UPDATE pull_requests SET head_ref = NULL")


def test_sync_with_tickets_fetches_the_branch_names_an_earlier_version_left_out(workspace: Workspace) -> None:
    workspace.invoke("sync", "--since", "2025-12-01")
    forget_branch_names(workspace)
    workspace.config.write_text(workspace.config.read_text() + TICKETS)

    output = workspace.invoke("sync", "--since", "2025-12-01")

    assert "acme/api: 9 fetched, 0 skipped of 9 updated" in output
    rows = json.loads(workspace.invoke("prs", "--since", "2026-11-30", "--format", "json"))
    assert {row["number"]: row["ticket"] for row in rows}[3] == "ABC-1"


def test_sync_without_tickets_does_not_fetch_again_for_branch_names(workspace: Workspace) -> None:
    workspace.invoke("sync", "--since", "2025-12-01")
    forget_branch_names(workspace)

    assert "acme/api: up to date, 9 checked (" in workspace.invoke("sync", "--since", "2025-12-01")
