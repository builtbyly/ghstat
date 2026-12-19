"""Sync two fixture repositories, then run every command in every format.

The expected numbers below were computed by hand from tests/fixtures/*.json with the
working hours in conftest.CONFIG: Europe/Amsterdam (UTC+1 in December), Monday to
Friday, 09:00 to 18:00. Fixture times are UTC, so 09:00Z is 10:00 local.

Team scope = carol (members) + alice, bob (github_team acme/core). Left out: #4
(Bot), #5 (exclude.logins), #6 (dave, not in the team), #20 (older than the sync
cutoff). Stacked: #3 (retargeted from feature-x) and #11 (base feature-y).
"""

import csv
import io
import json
import re

import pytest
from conftest import Workspace

from ghstat import cli

SINCE = ["--since", "2026-11-30"]

CYCLE_TIME = {
    "coding": (7, 2.71, 1.0, 4.4, 6.8),
    "pickup": (4, 4.75, 5.5, 6.0, 6.0),
    "review": (3, 3.83, 3.5, 6.65, 7.55),
    "merge": (5, 1.4, 1.0, 2.0, 2.0),
    "total": (5, 12.7, 12.5, 17.6, 19.2),
    "open_to_merge": (5, 10.7, 10.0, 15.4, 15.8),
    "review_rounds": (5, 0.4, 0.0, 1.0, 1.0),
}

COMMANDS = [
    ["cycle-time", *SINCE],
    ["cycle-time", *SINCE, "--group-by", "week"],
    ["size", *SINCE],
    ["throughput", *SINCE],
    ["reviewers", *SINCE],
    ["prs", *SINCE, "--slowest", "pickup", "--top", "3"],
    ["forecast", "3", "5", *SINCE],
    ["config"],
]


def as_json(workspace: Workspace, *args: str) -> list[dict]:
    return json.loads(workspace.invoke(*args, "--format", "json"))


def as_csv(workspace: Workspace, *args: str) -> list[dict]:
    return list(csv.DictReader(io.StringIO(workspace.invoke(*args, "--format", "csv"))))


def stats(row: dict) -> tuple:
    return (row["n"], row["mean"], row["p50"], row["p85"], row["p95"])


@pytest.fixture
def synced(workspace: Workspace) -> Workspace:
    output = workspace.invoke("sync")
    assert "acme/api: 9 fetched, 0 skipped of 9 updated" in output
    assert "acme/web: 3 fetched, 0 skipped of 3 updated" in output
    assert "acme/core: 2 team members" in output
    return workspace


@pytest.mark.parametrize("command", COMMANDS, ids=lambda command: " ".join(command))
def test_every_command_prints_the_same_rows_in_every_format(synced: Workspace, command: list[str]) -> None:
    json_rows = as_json(synced, *command)
    csv_rows = as_csv(synced, *command)
    table = synced.invoke(*command)
    assert json_rows
    assert len(csv_rows) == len(json_rows)
    for csv_row, json_row in zip(csv_rows, json_rows):
        assert list(csv_row) == list(json_row)
        assert csv_row == {key: "" if value is None else str(value) for key, value in json_row.items()}
    first_column = next(iter(json_rows[0]))
    for row in json_rows:
        assert str(row[first_column]) in table


def test_cycle_time(synced: Workspace) -> None:
    rows = as_json(synced, "cycle-time", *SINCE)
    assert [row["metric"] for row in rows] == list(CYCLE_TIME)
    for row in rows:
        assert stats(row) == pytest.approx(CYCLE_TIME[row["metric"]]), row["metric"]
    assert {row["unit"] for row in rows if row["metric"] != "review_rounds"} == {"hours"}


def test_cycle_time_table_shows_the_numbers(synced: Workspace) -> None:
    table = synced.invoke("cycle-time", *SINCE)
    review_line = next(line for line in table.splitlines() if line.split()[:1] == ["review"])
    assert review_line.split()[1:6] == ["3", "3.8", "3.5", "6.7", "7.5"]


TABLE_COMMANDS = [
    ["cycle-time"],
    ["cycle-time", "--group-by", "author"],
    ["throughput"],
    ["reviewers"],
    ["size"],
    ["prs", "--top", "20"],
    ["forecast", "3", "--by", "2027-01-31"],
]


@pytest.mark.parametrize("command", TABLE_COMMANDS, ids=" ".join)
def test_tables_fit_an_80_column_terminal_without_cutting_numbers(
    synced: Workspace, monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    monkeypatch.setenv("COLUMNS", "80")
    lines = synced.invoke(*command, *SINCE).splitlines()
    assert max(len(line) for line in lines) <= 80
    assert not re.search(r"[\d.-]…", "\n".join(lines))
    header = lines[next(i for i, line in enumerate(lines) if line.strip().startswith("─")) - 1]
    assert "…" not in header
    monkeypatch.setenv("COLUMNS", "200")
    wide = synced.invoke(*command, *SINCE).splitlines()
    assert _notes(lines) == _notes(wide)


def _notes(lines: list[str]) -> list[str]:
    last_row = max(i for i, line in enumerate(lines) if line.startswith(" "))
    return [line for line in lines[last_row + 1 :] if line and "more column" not in line]


@pytest.mark.parametrize(
    ("command", "title"),
    [
        (["cycle-time"], "Cycle time (working hours, since 2026-11-30)"),
        (["throughput"], "Throughput (PRs per week, since 2026-11-30)"),
        (["reviewers"], "Reviewers (pickup in working hours, since 2026-11-30)"),
    ],
)
def test_each_table_starts_with_a_left_aligned_title(synced: Workspace, command: list[str], title: str) -> None:
    assert synced.invoke(*command, *SINCE).splitlines()[0] == title


def test_notes_follow_the_table_in_a_fixed_order(synced: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "80")
    lines = synced.invoke("prs", "--top", "5", *SINCE).splitlines()
    hidden = next(i for i, line in enumerate(lines) if "more columns in a wider terminal" in line)
    legend = next(i for i, line in enumerate(lines) if line.startswith("-  "))
    pointer = next(i for i, line in enumerate(lines) if line.startswith("Terms: "))
    assert hidden < legend < pointer


def test_throughput_legend_explains_wip(synced: Workspace) -> None:
    assert re.search(r"^wip +PRs open at the end of the week$", synced.invoke("throughput", *SINCE), re.M)


def test_config_wraps_long_values_instead_of_cutting_them(
    synced: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "80")
    out = synced.invoke("config")
    database = next(row["value"] for row in json.loads(synced.invoke("config", "--json")) if row["key"] == "database")
    assert database.replace(" ", "") in "".join(line[27:].strip() for line in out.splitlines())
    assert max(map(len, out.splitlines())) <= 80


def test_cycle_time_include_stacked_adds_stacked_pickup_and_review(synced: Workspace) -> None:
    rows = {row["metric"]: row for row in as_json(synced, "cycle-time", *SINCE, "--include-stacked")}
    assert stats(rows["pickup"]) == pytest.approx((6, 5.0, 5.5, 6.75, 8.25))
    assert stats(rows["review"]) == pytest.approx((5, 2.3, 0.0, 5.3, 7.1))
    assert stats(rows["coding"]) == pytest.approx(CYCLE_TIME["coding"])


def test_cycle_time_in_calendar_hours(synced: Workspace) -> None:
    rows = {row["metric"]: row for row in as_json(synced, "cycle-time", *SINCE, "--calendar")}
    assert stats(rows["total"]) == pytest.approx((5, 40.3, 31.0, 66.2, 82.4))


def test_cycle_time_group_by_repo(synced: Workspace) -> None:
    rows = as_json(synced, "cycle-time", *SINCE, "--group-by", "repo")
    coding = {row["repo"]: stats(row) for row in rows if row["metric"] == "coding"}
    assert coding.keys() == {"acme/api", "acme/web"}
    assert coding["acme/api"] == pytest.approx((5, 3.0, 1.0, 5.6, 7.2))
    assert coding["acme/web"] == pytest.approx((2, 2.0, 2.0, 2.7, 2.9))


def test_cycle_time_group_by_week(synced: Workspace) -> None:
    rows = as_json(synced, "cycle-time", *SINCE, "--group-by", "week")
    merged = {row["week"]: row["n"] for row in rows if row["metric"] == "total"}
    assert merged == {"2026-11-30": 1, "2026-12-07": 2, "2026-12-14": 2}


def test_cycle_time_adhoc_phase(synced: Workspace) -> None:
    rows = as_json(synced, "cycle-time", *SINCE, "--from", "review_requested", "--to", "approved")
    assert [row["metric"] for row in rows] == ["review_requested_to_approved"]
    assert stats(rows[0]) == pytest.approx((2, 11.25, 11.25, 13.175, 13.725), abs=0.006)


def test_size(synced: Workspace) -> None:
    rows = as_json(synced, "size", *SINCE)
    by_key = {(row["size"], row["metric"]): stats(row) for row in rows}
    assert [row["size"] for row in rows] == sorted((row["size"] for row in rows), key=["XS", "S", "M", "L", "XL"].index)
    assert by_key[("XS", "coding")] == pytest.approx((2, 1.0, 1.0, 1.0, 1.0))
    assert ("XS", "pickup") not in by_key
    assert by_key[("S", "total")] == pytest.approx((2, 12.0, 12.0, 17.6, 19.2))
    assert by_key[("M", "pickup")] == pytest.approx((2, 4.0, 4.0, 5.4, 5.8))
    assert by_key[("L", "review")] == pytest.approx((1, 3.5, 3.5, 3.5, 3.5))
    assert by_key[("L", "review_rounds")] == pytest.approx((1, 1.0, 1.0, 1.0, 1.0))


def test_throughput(synced: Workspace) -> None:
    assert as_json(synced, "throughput", *SINCE) == [
        {"week": "2026-11-30", "merged": 1, "wip": 1},
        {"week": "2026-12-07", "merged": 2, "wip": 1},
        {"week": "2026-12-14", "merged": 2, "wip": 2},
    ]


def test_reviewers(synced: Workspace) -> None:
    rows = as_json(synced, "reviewers", *SINCE)
    summary = [
        (row["reviewer"], row["reviews"], row["prs"], row["share_pct"], row["cumulative_pct"], row["pickup_n"])
        for row in rows
    ]
    assert summary == [
        ("bob", 4, 3, 50.0, 50.0, 2),
        ("alice", 3, 3, 37.5, 87.5, 2),
        ("carol", 1, 1, 12.5, 100.0, 0),
    ]
    pickup = {row["reviewer"]: [row[f"pickup_{stat}"] for stat in ("mean", "p50", "p85", "p95")] for row in rows}
    assert pickup["bob"] == pytest.approx([5.5, 5.5, 5.85, 5.95])
    assert pickup["alice"] == pytest.approx([4.0, 4.0, 5.4, 5.8])
    assert pickup["carol"] == [None] * 4


def test_reviewers_anonymized(synced: Workspace) -> None:
    output = synced.invoke("reviewers", *SINCE, "--anonymize", "--format", "json")
    rows = json.loads(output)
    assert sorted(row["reviewer"] for row in rows) == ["reviewer-1", "reviewer-2", "reviewer-3"]
    assert [row["reviews"] for row in rows] == [4, 3, 1]
    for login in ("alice", "bob", "carol"):
        assert login not in output
    assert output == synced.invoke("reviewers", *SINCE, "--anonymize", "--format", "json")


def test_group_by_author_anonymized(synced: Workspace) -> None:
    output = synced.invoke("cycle-time", *SINCE, "--group-by", "author", "--anonymize", "--format", "csv")
    assert {"author-1", "author-2", "author-3"} <= set(output.replace(",", " ").split())
    for login in ("alice", "bob", "carol"):
        assert login not in output


def test_prs_slowest_pickup(synced: Workspace) -> None:
    rows = as_json(synced, "prs", *SINCE, "--slowest", "pickup", "--top", "3")
    assert [(row["repo"], row["number"], row["pickup"]) for row in rows] == [
        ("acme/api", 1, 6.0),
        ("acme/api", 2, 6.0),
        ("acme/web", 10, 5.0),
    ]


def test_prs_lists_phase_durations_per_pull_request(synced: Workspace) -> None:
    rows = as_json(synced, "prs", *SINCE)
    assert [row["number"] for row in rows] == [7, 11, 8, 10, 3, 2, 1]
    by_number = {row["number"]: row for row in rows}
    phases = ("coding", "pickup", "review", "merge", "total", "open_to_merge", "review_rounds")
    assert [by_number[2][name] for name in phases] == [8.0, 6.0, 0.0, 2.0, 16.0, 15.0, 0]
    assert (by_number[2]["size"], by_number[2]["lines"], by_number[2]["stacked"]) == ("M", 150, False)
    assert [by_number[3][name] for name in phases] == [1.0, None, None, 1.0, 11.0, 10.0, 0]
    assert (by_number[3]["size"], by_number[3]["lines"], by_number[3]["stacked"]) == ("XS", 5, True)
    assert [by_number[8][name] for name in phases] == [1.0, 2.0, None, None, None, None, None]
    assert by_number[8]["state"] == "closed"
    assert [by_number[10][name] for name in phases] == [3.0, 5.0, 3.5, 1.0, 12.5, 9.5, 1]


def test_prs_rejects_an_unknown_phase(synced: Workspace) -> None:
    assert "--slowest 'lunch'" in synced.fail("prs", "--slowest", "lunch")


def test_repo_option_covers_all_authors_but_not_bots(synced: Workspace) -> None:
    rows = {row["metric"]: row for row in as_json(synced, "cycle-time", *SINCE, "--repo", "acme/api")}
    assert stats(rows["total"]) == pytest.approx((4, 13.0, 13.5, 18.2, 19.4))


def test_scope_with_explicit_members(synced: Workspace) -> None:
    rows = {row["metric"]: row for row in as_json(synced, "cycle-time", *SINCE, "--scope", "solo")}
    assert stats(rows["total"]) == pytest.approx((1, 20.0, 20.0, 20.0, 20.0))
    assert rows["review"]["n"] == 1


def test_config_shows_resolved_team(synced: Workspace) -> None:
    rows = {row["key"]: row["value"] for row in as_json(synced, "config")}
    assert rows["scopes.team.github_team"] == "acme/core: alice, bob"
    assert rows["scopes.team.members"] == "carol"
    assert rows["phases.open_to_merge"] == "opened -> merged"
    assert rows["working_hours.timezone"] == "Europe/Amsterdam"
    assert rows["synced.acme/api"] == "2026-12-18 17:00 UTC"


def test_since_excludes_older_work(synced: Workspace) -> None:
    rows = {row["metric"]: row for row in as_json(synced, "cycle-time", "--since", "2026-12-10")}
    assert rows["total"]["n"] == 3
    assert rows["coding"]["n"] == 4


def test_analysis_before_sync_explains_what_to_do(workspace: Workspace) -> None:
    assert "run `ghstat sync` first" in workspace.fail("cycle-time")


def test_both_scope_and_repo_is_an_error(synced: Workspace) -> None:
    assert "either --scope or --repo" in synced.fail("cycle-time", "--scope", "team", "--repo", "acme/api")


def test_help_command_shows_the_overview_and_each_command(workspace: Workspace) -> None:
    overview = workspace.invoke("help")
    assert "cycle-time" in overview and "reviewers" in overview
    assert "pickup          ready for review → first review" in workspace.invoke("help", "cycle-time")
    unknown = workspace.runner.invoke(cli.app, ["help", "nope"])
    assert unknown.exit_code == 1
    assert "ghstat help" in unknown.stderr


@pytest.mark.parametrize("command", COMMANDS, ids=lambda command: " ".join(command))
def test_json_flag_matches_format_json(synced: Workspace, command: list[str]) -> None:
    assert json.loads(synced.invoke(*command, "--json")) == as_json(synced, *command)


def test_json_flag_refuses_a_conflicting_format(synced: Workspace) -> None:
    result = synced.runner.invoke(cli.app, ["cycle-time", "--json", "--format", "csv"])
    assert result.exit_code == 1
    assert "--json and --format csv disagree" in result.stderr


def test_size_table_has_one_row_per_bucket_with_its_line_range(synced: Workspace) -> None:
    json_rows = as_json(synced, "size", *SINCE)
    table = synced.invoke("size", *SINCE)
    buckets = ("XS", "S", "M", "L", "XL")
    lines = {line.split()[0]: line.split() for line in table.splitlines() if line.split()[:1] in ([b] for b in buckets)}
    assert list(lines) == ["XS", "S", "M", "L", "XL"]
    assert lines["XS"][1:3] == ["<", "10"]
    assert lines["S"][1] == "10-49"
    assert lines["XL"][1] == "1000+"
    total_p50 = {row["size"]: row["p50"] for row in json_rows if row["metric"] == "total"}
    for bucket, p50 in total_p50.items():
        assert f"{p50:.1f}" in lines[bucket]


def test_configured_percentiles_name_the_columns_everywhere(synced: Workspace) -> None:
    synced.config.write_text(synced.config.read_text() + "\n[stats]\npercentiles = [50, 80, 95]\n")
    cycle = as_json(synced, "cycle-time", *SINCE)
    reviewers = as_json(synced, "reviewers", *SINCE)
    assert list(cycle[0])[:6] == ["metric", "n", "mean", "p50", "p80", "p95"]
    assert {"pickup_p50", "pickup_p80", "pickup_p95"} <= set(reviewers[0])
    assert "p85" not in synced.invoke("cycle-time", *SINCE)
    assert "stats.percentiles" in synced.invoke("config")


@pytest.mark.parametrize("command", ["cycle-time", "size", "prs", "throughput", "reviewers", "forecast"])
def test_tables_point_to_their_command_help_and_the_glossary(synced: Workspace, command: str) -> None:
    args = [command, *(["3"] if command == "forecast" else []), *SINCE]
    output = synced.invoke(*args)
    assert f"How to use: ghstat {command} help" in output
    if command not in ("throughput", "forecast"):
        assert "Terms: ghstat help phases · events · stats" in output
    assert "How to use" not in synced.invoke(*args, "--json")


@pytest.mark.parametrize(
    ("topic", "text"),
    [
        ("phases", "ready for review → first review"),
        ("events", "converted_to_draft"),
        ("stats", "85% took at most this long"),
        ("forecast", "10,000 possible futures"),
    ],
)
def test_help_explains_the_terms(workspace: Workspace, topic: str, text: str) -> None:
    output = workspace.invoke("help", topic)
    assert text in output
    assert "[bold]" not in output
    assert topic in workspace.invoke("help").split("Explain the terms:")[1]


def test_a_numeric_column_with_only_missing_values_stays_right_aligned(
    synced: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "80")
    lines = synced.invoke("prs", "--top", "3", *SINCE).splitlines()
    header = next(line for line in lines if " review " in line)
    row = next(line for line in lines if line.split()[:2] == ["acme/api", "7"])
    end = header.index(" review ") + len(" review")
    assert row[end - 1] == "-"


AREAS = """
[areas]
api = ["src/**"]
web = ["web/**"]
lib = ["src/lib.py"]
"""


@pytest.fixture
def with_areas(synced: Workspace) -> Workspace:
    synced.config.write_text(synced.config.read_text() + AREAS)
    return synced


def test_area_keeps_only_pull_requests_that_touch_it(with_areas: Workspace) -> None:
    rows = as_json(with_areas, "throughput", *SINCE, "--area", "web")
    assert [row["merged"] for row in rows] == [0, 0, 2]


def test_group_by_area_counts_a_pull_request_in_every_area_it_touches(with_areas: Workspace) -> None:
    rows = as_json(with_areas, "cycle-time", *SINCE, "--group-by", "area")
    totals = {row["area"]: row["n"] for row in rows if row["metric"] == "total"}
    # #2 touches src/lib.py, so it is in api and lib; #3 only touches README.md and an ignored generated file.
    assert totals == {"api": 2, "lib": 1, "other": 1, "web": 2}


def test_area_must_be_defined(with_areas: Workspace) -> None:
    assert "--area 'mobile' is not defined; areas: api, web, lib" in with_areas.fail("throughput", "--area", "mobile")


def test_group_by_area_needs_areas_in_the_config(synced: Workspace) -> None:
    assert "needs an [areas] table" in synced.fail("cycle-time", "--group-by", "area")


def test_config_lists_the_areas(with_areas: Workspace) -> None:
    rows = {row["key"]: row["value"] for row in as_json(with_areas, "config")}
    assert rows["areas.api"] == "src/**"


def test_until_ends_the_period_after_that_day(synced: Workspace) -> None:
    rows = as_json(synced, "throughput", *SINCE, "--until", "2026-12-09")
    assert [(row["week"], row["merged"]) for row in rows] == [("2026-11-30", 1), ("2026-12-07", 1)]
    totals = {row["metric"]: row["n"] for row in as_json(synced, "cycle-time", *SINCE, "--until", "2026-12-09")}
    assert totals["total"] == 2
    assert "2026-11-30 to 2026-12-09" in synced.invoke("cycle-time", *SINCE, "--until", "2026-12-09")


def test_until_before_since_is_an_error(synced: Workspace) -> None:
    assert "is before the start of the period" in synced.fail("cycle-time", *SINCE, "--until", "2026-11-01")


def test_forecast_says_when_the_pull_requests_merge(synced: Workspace) -> None:
    # Full weeks since 30 November: 1 merged, then 2; the week of 14 December has not ended.
    rows = as_json(synced, "forecast", "3", *SINCE, "--start", "2027-01-04")
    assert [row["chance_pct"] for row in rows] == [50, 85, 95]
    assert all(2 <= row["weeks"] <= 3 for row in rows)
    assert rows[-1]["done_by"] == "2027-01-24"
    output = synced.invoke("forecast", "3", *SINCE, "--start", "2027-01-04")
    assert "history: 2 weeks from 2026-11-30, 1-2 a week, mean 1.5" in output
    assert "only 2 weeks of history" in output


def test_forecast_rejects_an_until_after_today(synced: Workspace) -> None:
    message = synced.fail("forecast", "3", *SINCE, "--until", "2027-03-31")
    assert "is after today" in message and "--by 2027-03-31" in message


def test_forecast_gives_the_chance_to_meet_a_deadline(synced: Workspace) -> None:
    rows = as_json(synced, "forecast", "2", "6", *SINCE, "--start", "2027-01-04", "--by", "2027-01-17")
    assert [(row["prs"], row["weeks"], row["chance_pct"]) for row in rows] == [(2, 2, 100), (6, 2, 0)]


def test_forecast_says_how_many_merge_by_a_date(synced: Workspace) -> None:
    rows = as_json(synced, "forecast", *SINCE, "--start", "2027-01-04", "--by", "2027-01-17")
    assert all(2 <= row["prs"] <= 4 for row in rows)
    assert rows[0]["prs"] >= rows[-1]["prs"]


def test_forecast_needs_a_count_or_a_deadline(synced: Workspace) -> None:
    assert "give a number of pull requests" in synced.fail("forecast")


@pytest.mark.parametrize("columns", ["60", "40"])
def test_a_narrow_terminal_drops_columns_or_wraps_but_never_cuts_a_number(
    with_areas: Workspace, monkeypatch: pytest.MonkeyPatch, columns: str
) -> None:
    monkeypatch.setenv("COLUMNS", columns)
    monkeypatch.setenv("FORCE_COLOR", "1")
    output = re.sub(r"\x1b\[[\d;]*m", "", with_areas.invoke("cycle-time", *SINCE, "--group-by", "area"))
    assert "dim: under 5 PRs" in output
    assert "…" not in output
    assert not re.search(r"\d\.(?!\d)", output)
    if columns == "60":
        assert "in a wider terminal or with --format csv" in output
        assert max(len(line) for line in output.splitlines()) <= 60


def test_an_area_that_matches_no_file_gets_a_warning(with_areas: Workspace) -> None:
    with_areas.config.write_text(with_areas.config.read_text() + 'docs = ["Docs/**"]\n')
    result = with_areas.runner.invoke(cli.app, ["cycle-time", *SINCE, "--group-by", "area"])
    assert result.exit_code == 0
    assert "warning: area 'docs' (Docs/**) matches no changed file" in result.stderr
    assert "area 'api'" not in result.stderr
    quiet = with_areas.runner.invoke(cli.app, ["cycle-time", *SINCE])
    assert "warning" not in quiet.stderr


def test_rows_with_few_pull_requests_are_dimmed_in_a_color_terminal(
    with_areas: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    lines = with_areas.invoke("cycle-time", *SINCE, "--group-by", "area").splitlines()
    dim = "\x1b[2m"
    assert all(dim in line for line in lines if re.match(r"\S*\s*(lib|other)\s", re.sub(r"\x1b\[[\d;]*m", "", line)))
    assert any(line.startswith("dim: under 5 PRs") for line in lines)


def test_without_color_nothing_is_dimmed_and_n_carries_the_meaning(
    with_areas: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("NO_COLOR", "1")
    output = with_areas.invoke("cycle-time", *SINCE, "--group-by", "area")
    assert "\x1b[" not in output
    assert "dim:" not in output


@pytest.mark.parametrize("topic", ["phases", "events", "stats", "forecast"])
def test_help_topics_fit_a_60_column_terminal(workspace: Workspace, topic: str) -> None:
    lines = workspace.invoke("help", topic).splitlines()
    assert max(len(line) for line in lines) <= 60


def test_help_topics_show_what_you_type_in_cyan(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert "\x1b[1;36mghstat prs --slowest merge\x1b[0m" in workspace.invoke("help", "stats")
    monkeypatch.setenv("NO_COLOR", "1")  # removes color, keeps bold, as the NO_COLOR convention says
    assert "36m" not in workspace.invoke("help", "stats")


@pytest.mark.parametrize("command", ["cycle-time", "size", "throughput", "reviewers", "prs", "tickets", "forecast"])
def test_command_help_works_in_both_orders_and_shows_examples(workspace: Workspace, command: str) -> None:
    trailing = workspace.invoke(command, "help")
    assert trailing == workspace.invoke(command, "--help")
    assert "Examples" in trailing or "ghstat forecast 46 62" in trailing
    if command != "forecast":  # ghstat help forecast is the topic, which points to the options
        assert trailing == workspace.invoke("help", command)


def test_option_help_keeps_the_config_section_names(workspace: Workspace) -> None:
    output = " ".join(workspace.invoke("cycle-time", "--help").split())
    assert "A [scopes] name from the config" in output
    assert "An [areas] name from the config" in output
    assert "--from opened --to merged" in output


def test_messages_start_with_a_colored_prefix_and_stay_plain_without_color(
    synced: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert "\x1b[1;31merror:\x1b[0m" in synced.fail("throughput", "--area", "nope")
    monkeypatch.setenv("NO_COLOR", "1")
    output = synced.fail("throughput", "--area", "nope")
    assert "31m" not in output and "error:" in output


def test_help_pointers_color_the_shorthand_topic_names(synced: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    pointer = next(line for line in synced.invoke("cycle-time", *SINCE).splitlines() if line.startswith("Terms:"))
    cyan = "\x1b[1;36m"
    assert f"{cyan}events\x1b[0m" in pointer and f"{cyan}stats\x1b[0m" in pointer
    assert f"{cyan} ·" not in pointer


def test_prose_that_names_the_tool_is_not_colored_as_a_command() -> None:
    from ghstat.style import TYPED_PATTERN

    assert [m.group() for m in TYPED_PATTERN.finditer("see the ghstat repo; run ghstat help forecast")] == [
        "ghstat help forecast"
    ]


def test_forecast_leads_with_the_answer_in_each_mode(synced: Workspace) -> None:
    start = ["--start", "2027-01-04"]
    dates = synced.invoke("forecast", "3", *SINCE, *start)
    assert re.search(r"^3 PRs: 50% by 2027-\d\d-\d\d, 85% by 2027-\d\d-\d\d$", dates, re.MULTILINE)
    chance = synced.invoke("forecast", "2", "6", *SINCE, *start, "--by", "2027-01-17")
    assert "On track for 2027-01-17: 100% chance of all 2" in chance
    assert "Off track for 2027-01-17: 0% chance of all 6" in chance
    count = synced.invoke("forecast", *SINCE, *start, "--by", "2027-01-17")
    assert re.search(r"^By 2027-01-17: 85% sure of at least \d+ merged$", count, re.MULTILINE)


@pytest.mark.parametrize(("chance", "verdict"), [(100, "On track"), (85, "On track"), (84, "At risk"), (50, "At risk"),
                                                 (49, "Off track"), (0, "Off track")])
def test_forecast_verdict_thresholds(chance: int, verdict: str) -> None:
    assert cli._verdict(chance) == verdict


def test_forecast_says_which_days_a_deadline_leaves_out(synced: Workspace) -> None:
    start = ["--start", "2027-01-04"]
    assert "the last 3 days are left out" in synced.invoke("forecast", "2", *SINCE, *start, "--by", "2027-01-20")
    assert "left out" not in synced.invoke("forecast", "2", *SINCE, *start, "--by", "2027-01-17")


def test_forecast_of_a_count_warns_that_work_grows(synced: Workspace) -> None:
    growth = "assumes the work does not grow"
    assert growth in synced.invoke("forecast", "2", *SINCE)
    assert growth not in synced.invoke("forecast", *SINCE, "--by", "2027-01-17")


def test_forecast_answer_goes_to_stderr_with_csv(synced: Workspace) -> None:
    result = synced.runner.invoke(cli.app, ["forecast", "2", *SINCE, "--format", "csv"])
    assert result.stdout.startswith("prs,chance_pct,weeks,done_by")
    assert "2 PRs: 50% by" in result.stderr


def test_forecast_text_fits_60_columns(synced: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "60")
    output = synced.invoke("forecast", "2", "6", *SINCE, "--start", "2027-01-04", "--by", "2027-01-20")
    assert all(len(line.rstrip()) <= 60 for line in output.splitlines())


TICKETS = """
[tickets]
pattern = '[A-Z][A-Z0-9]+-[0-9]+'
"""


@pytest.fixture
def with_tickets(synced: Workspace) -> Workspace:
    """Keys in the fixtures: ABC-1 in the title of #1 and #11 and in the branch of #3; ABC-2 first of two in the
    title of #2 and in the branch of #9; ABC-3 in the branch of #7, which is open; none in #8, #10 and #13."""
    synced.config.write_text(synced.config.read_text() + TICKETS)
    return synced


def test_tickets_counts_merged_pull_requests_per_ticket(with_tickets: Workspace) -> None:
    # Merged since 2026-11-30: ABC-1 has #1, #3 and #11, ABC-2 has #2, and #10 names no ticket.
    assert as_json(with_tickets, "tickets", *SINCE) == [
        {"tickets": 2, "prs": 4, "mean": 2.0, "p50": 2.0, "p85": 2.7, "p95": 2.9, "no_ticket": 1, "no_ticket_pct": 20.0}
    ]


def test_tickets_counts_the_pull_requests_merged_in_the_period(with_tickets: Workspace) -> None:
    # The whole synced year adds #9 to ABC-2: 3 and 2 pull requests, and 1 of 6 names no ticket.
    row = as_json(with_tickets, "tickets")[0]
    assert (row["tickets"], row["prs"], row["mean"], row["no_ticket"], row["no_ticket_pct"]) == (2, 5, 2.5, 1, 16.7)
    until = as_json(with_tickets, "tickets", *SINCE, "--until", "2026-12-09")[0]
    assert (until["tickets"], until["prs"], until["no_ticket"]) == (2, 2, 0)


def test_tickets_leads_with_the_answer(with_tickets: Workspace) -> None:
    lines = with_tickets.invoke("tickets", *SINCE).splitlines()
    assert lines[0] == "PRs per ticket (merged PRs, since 2026-11-30)"
    assert lines[1] == "Per ticket: 2.0 PRs on average, 2.7 to be safe (p85)"
    assert lines[2] == "No ticket: 1 of 5 merged PRs (20.0%)"
    row = next(line for line in lines if line.split()[:1] == ["2"])
    assert row.split() == ["2", "4", "2.0", "2.0", "2.7", "2.9", "1", "20.0"]


def test_tickets_says_when_the_number_rests_on_few_tickets(with_tickets: Workspace) -> None:
    assert "only 2 tickets: a rough number" in with_tickets.invoke("tickets", *SINCE)


def test_tickets_prints_the_same_rows_in_every_format(with_tickets: Workspace) -> None:
    json_rows = as_json(with_tickets, "tickets", *SINCE)
    csv_rows = as_csv(with_tickets, "tickets", *SINCE)
    assert [list(row) for row in csv_rows] == [list(row) for row in json_rows]
    assert csv_rows == [{key: str(value) for key, value in row.items()} for row in json_rows]
    result = with_tickets.runner.invoke(cli.app, ["tickets", *SINCE, "--format", "csv"])
    assert result.stdout.startswith("tickets,prs,mean,p50,p85,p95,no_ticket,no_ticket_pct")
    assert "Per ticket: 2.0 PRs on average" in result.stderr


def test_tickets_without_a_ticket_in_the_period_says_so(with_tickets: Workspace) -> None:
    with_tickets.config.write_text(with_tickets.config.read_text().replace("[A-Z][A-Z0-9]+-[0-9]+", "XYZ-[0-9]+"))
    assert as_json(with_tickets, "tickets", *SINCE) == [
        {"tickets": 0, "prs": 0, "mean": None, "p50": None, "p85": None, "p95": None, "no_ticket": 5,
         "no_ticket_pct": 100.0}
    ]
    lines = with_tickets.invoke("tickets", *SINCE).splitlines()
    assert lines[1] == "No ticket: 5 of 5 merged PRs (100.0%)"
    assert "Per ticket" not in "\n".join(lines)


def test_tickets_needs_a_tickets_table_in_the_config(synced: Workspace) -> None:
    message = synced.fail("tickets")
    assert "ghstat tickets needs a [tickets] table in the config" in message
    assert "pattern = '[A-Z][A-Z0-9]+-[0-9]+'" in message


@pytest.mark.parametrize("columns", ["80", "60"])
def test_tickets_fits_a_narrow_terminal_without_cutting_numbers(
    with_tickets: Workspace, monkeypatch: pytest.MonkeyPatch, columns: str
) -> None:
    monkeypatch.setenv("COLUMNS", columns)
    output = with_tickets.invoke("tickets", *SINCE)
    assert max(len(line) for line in output.splitlines()) <= int(columns)
    assert "…" not in output
    assert "How to use: ghstat tickets help" in output
    assert "Forecast with it: ghstat help forecast" in output
    assert ("1 more column in a wider terminal" in output) == (columns == "60")


def test_prs_shows_the_ticket_of_each_pull_request(with_tickets: Workspace) -> None:
    rows = as_json(with_tickets, "prs", *SINCE)
    assert {row["number"]: row["ticket"] for row in rows} == {
        1: "ABC-1", 2: "ABC-2", 3: "ABC-1", 7: "ABC-3", 8: None, 10: None, 11: "ABC-1"
    }
    assert list(rows[0])[:3] == ["repo", "number", "ticket"]
    header = with_tickets.invoke("prs", *SINCE).splitlines()[2]
    assert header.split()[:3] == ["repo", "#", "ticket"]


def test_prs_drops_the_ticket_column_first_in_a_narrow_terminal(
    with_tickets: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    assert "ticket" in with_tickets.invoke("prs", *SINCE).splitlines()[2].split()
    monkeypatch.setenv("COLUMNS", "130")
    narrow = with_tickets.invoke("prs", *SINCE)
    assert "ticket" not in narrow.splitlines()[2].split()
    assert "1 more column in a wider terminal" in narrow


def test_prs_has_no_ticket_column_without_a_tickets_table(synced: Workspace) -> None:
    assert "ticket" not in as_json(synced, "prs", *SINCE)[0]
    assert "ticket" not in synced.invoke("prs", *SINCE).splitlines()[2].split()


def test_group_by_ticket_gives_one_block_per_ticket(with_tickets: Workspace) -> None:
    rows = as_json(with_tickets, "cycle-time", *SINCE, "--group-by", "ticket")
    totals = {row["ticket"]: row["n"] for row in rows if row["metric"] == "total"}
    assert totals == {"ABC-1": 3, "ABC-2": 1, "none": 1}
    assert list(dict.fromkeys(row["ticket"] for row in rows)) == ["ABC-1", "ABC-2", "ABC-3", "none"]
    table = with_tickets.invoke("cycle-time", *SINCE, "--group-by", "ticket")
    assert re.search(r"^none +PRs that name no ticket$", table, re.M)


def test_group_by_ticket_needs_a_tickets_table_in_the_config(synced: Workspace) -> None:
    assert "--group-by ticket needs a [tickets] table" in synced.fail("cycle-time", "--group-by", "ticket")


def test_config_shows_the_ticket_pattern(with_tickets: Workspace, synced: Workspace) -> None:
    rows = {row["key"]: row["value"] for row in as_json(with_tickets, "config")}
    assert rows["tickets.pattern"] == "[A-Z][A-Z0-9]+-[0-9]+"


def test_config_says_when_tickets_are_off(synced: Workspace) -> None:
    rows = {row["key"]: row["value"] for row in as_json(synced, "config")}
    assert rows["tickets.pattern"] == "not set: ticket columns are off"


def test_pull_requests_synced_before_branch_names_get_a_warning_that_names_the_fix(with_tickets: Workspace) -> None:
    import duckdb

    with duckdb.connect(str(with_tickets.database)) as connection:
        connection.execute("UPDATE pull_requests SET head_ref = NULL WHERE number IN (3, 11)")
    result = with_tickets.runner.invoke(cli.app, ["tickets", *SINCE, "--json"])
    assert result.exit_code == 0
    assert "warning: 2 pull requests were synced before ghstat stored branch names" in result.stderr
    assert "run `ghstat sync --since 2026-11-30`" in result.stderr
    # #3 names ABC-1 only in its branch, so it now counts as naming no ticket; #11 names it in the title.
    assert json.loads(result.stdout)[0]["no_ticket"] == 2
    quiet = with_tickets.runner.invoke(cli.app, ["throughput", *SINCE])
    assert "warning" not in quiet.stderr


def test_help_forecast_points_to_the_tickets_command(workspace: Workspace) -> None:
    assert "ghstat tickets" in workspace.invoke("help", "forecast")


def test_tickets_pointer_shows_the_command_in_cyan(with_tickets: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert "\x1b[1;36mghstat tickets help\x1b[0m" in with_tickets.invoke("tickets", *SINCE)


def test_prs_legend_says_a_dash_is_also_no_ticket(with_tickets: Workspace) -> None:
    assert re.search(r"^- +not reached yet, left out, or no ticket$", with_tickets.invoke("prs", *SINCE), re.M)


def test_prs_legend_does_not_mention_tickets_without_a_tickets_table(synced: Workspace) -> None:
    assert re.search(r"^- +not reached yet, or left out$", synced.invoke("prs", *SINCE), re.M)


def test_a_long_title_breaks_before_its_parenthesis(synced: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "50")
    lines = synced.invoke("forecast", "2", *SINCE, "--start", "2027-01-04", "--by", "2027-01-20").splitlines()
    assert lines[:2] == ["Forecast: chance of merging by 2027-01-20", "(from 2027-01-04)"]
