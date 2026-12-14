from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fake_github import FakeGitHub, load_repo_fixture
from typer.testing import CliRunner

from ghstat import cli
from ghstat.github import GraphQLClient

NOW = datetime(2026, 12, 18, 17, 0, tzinfo=timezone.utc)

CONFIG = """
default_scope = "team"

[working_hours]
timezone = "Europe/Amsterdam"
days = ["mon", "tue", "wed", "thu", "fri"]
start = "09:00"
end = "18:00"
holidays = ["2026-12-25"]

[exclude]
logins = ["deploy-pipeline"]

[size]
ignore_globs = ["**/*.lock", "**/generated/**"]
thresholds = { xs = 10, s = 50, m = 250, l = 1000 }

[phases.open_to_merge]
from = "opened"
to = "merged"

[scopes.team]
repos = ["acme/api", "acme/web"]
members = ["carol"]
github_team = "acme/core"

[scopes.solo]
repos = ["acme/api"]
members = ["alice"]
"""


@dataclass
class Workspace:
    config: Path
    database: Path
    github: FakeGitHub
    runner: CliRunner

    def invoke(self, *args: str) -> str:
        result = self.runner.invoke(cli.app, list(args))
        assert result.exit_code == 0, result.output
        return result.stdout

    def fail(self, *args: str) -> str:
        result = self.runner.invoke(cli.app, list(args))
        assert result.exit_code == 1, result.output
        return result.stderr


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    config = tmp_path / "config.toml"
    config.write_text(CONFIG)
    database = tmp_path / "ghstat.duckdb"
    monkeypatch.setenv("GHSTAT_CONFIG", str(config))
    monkeypatch.setenv("GHSTAT_DB", str(database))
    monkeypatch.setenv("COLUMNS", "300")
    github = FakeGitHub(
        {"acme/api": load_repo_fixture("acme_api"), "acme/web": load_repo_fixture("acme_web")},
        teams={"acme/core": ["alice", "Bob"]},
    )
    monkeypatch.setattr(cli, "now", lambda: NOW)
    monkeypatch.setattr(
        cli, "github_client", lambda: GraphQLClient("test-token", transport=github.transport(), sleep=lambda _: None)
    )
    return Workspace(config=config, database=database, github=github, runner=CliRunner())
