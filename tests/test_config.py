import tomllib
from datetime import date, time
from pathlib import Path

import pytest

from ghstat.config import ConfigError, load_config, parse_config, resolve_scope
from ghstat.events import EventType

DESIGN = Path(__file__).parents[1] / "docs" / "design.md"


def design_example() -> str:
    text = DESIGN.read_text()
    start = text.index("```toml") + len("```toml")
    return text[start : text.index("```", start)]


def test_the_design_example_parses() -> None:
    config = parse_config(tomllib.loads(design_example()))
    assert config.default_scope == "me"
    assert config.working_hours.timezone.key == "Europe/Amsterdam"
    assert config.working_hours.days == frozenset(range(5))
    assert (config.working_hours.start, config.working_hours.end) == (time(9), time(18))
    assert config.working_hours.holidays == {date(2026, 12, 25), date(2026, 12, 26)}
    assert config.exclude_logins == {"some-pipeline-bot"}
    assert config.size.thresholds == (("XS", 10), ("S", 50), ("M", 250), ("L", 1000))
    assert config.phases[0].name == "open_to_merge"
    assert (config.phases[0].from_event, config.phases[0].to_event) == (EventType.OPENED, EventType.MERGED)
    assert config.scopes["me"].members == {"alice"}
    assert config.scopes["team"].github_team == "acme/platform"
    assert config.scopes["team"].repos == ("acme/backend", "acme/frontend")
    assert config.ticket_pattern.pattern == "[A-Z][A-Z0-9]+-[0-9]+"


def test_missing_file_gives_defaults(tmp_path: Path) -> None:
    config = load_config(tmp_path / "missing.toml")
    assert config.default_scope is None
    assert config.scopes == {}
    assert config.working_hours.timezone.key == "UTC"
    assert config.size.thresholds == (("XS", 10), ("S", 50), ("M", 250), ("L", 1000))


def test_invalid_toml_is_a_config_error(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("default_scope = ")
    with pytest.raises(ConfigError):
        load_config(path)


@pytest.mark.parametrize(
    ("toml", "message"),
    [
        ('default_scope = "nope"', "default_scope 'nope'"),
        ('[phases.x]\nfrom = "opened"\nto = "shipped"', "unknown event 'shipped'"),
        ('[phases.pickup]\nfrom = "opened"\nto = "merged"', "preset phase"),
        ('[phases.x]\nfrom = "opened"', "needs both from and to"),
        ('[working_hours]\ntimezone = "Mars/Olympus"', "unknown timezone"),
        ('[working_hours]\nstart = "18:00"\nend = "09:00"', "must be after start"),
        ('[working_hours]\ndays = ["monday"]', "unknown days"),
        ("[size]\nthresholds = { xs = 50, s = 10 }", "increase strictly"),
        ('[scopes.a]\nrepos = ["not-a-repo"]', "owner/name"),
        ("[scopes.a]\nrepos = []", "at least one repo"),
        ('[scopes.a]\nrepos = ["o/r"]\ngithub_team = "team"', "org/team-slug"),
        ('scope = "typo"', "unknown keys ['scope']"),
        ("[stats]\npercentiles = [85, 50]", "increasing whole numbers"),
        ("[stats]\npercentiles = [50, 100]", "between 1 and 99"),
        ("[stats]\npercentiles = []", "1 to 4"),
        ("[stats]\npercentiles = [50, 80.5]", "whole numbers"),
        ("[tickets]\npattern = 'ABC-([0-9]+'", "[tickets] pattern is not a valid regular expression"),
        ("[tickets]\npattern = 7", "[tickets] pattern must be a regular expression in quotes"),
        ("[tickets]\npattern = ''", "[tickets] pattern must be a regular expression in quotes"),
        ("[tickets]", "[tickets] needs a pattern"),
        ("[tickets]\npattern = 'ABC-[0-9]+'\nproject = 'ABC'", "unknown keys ['project']"),
    ],
)
def test_invalid_config_is_rejected_with_a_clear_message(toml: str, message: str) -> None:
    with pytest.raises(ConfigError, match=None) as raised:
        parse_config(tomllib.loads(toml))
    assert message in str(raised.value)


def test_native_toml_dates_and_times_are_accepted() -> None:
    config = parse_config(tomllib.loads("[working_hours]\nstart = 08:30:00\nholidays = [2026-12-25]"))
    assert config.working_hours.start == time(8, 30)
    assert config.working_hours.holidays == {date(2026, 12, 25)}


def test_resolve_scope() -> None:
    config = parse_config(tomllib.loads(design_example()))
    assert resolve_scope(config, None, None).name == "me"
    assert resolve_scope(config, "team", None).name == "team"
    adhoc = resolve_scope(config, None, "octo/repo")
    assert (adhoc.repos, adhoc.has_team) == (("octo/repo",), False)
    with pytest.raises(ConfigError, match="either --scope or --repo"):
        resolve_scope(config, "team", "octo/repo")
    with pytest.raises(ConfigError, match="unknown scope 'other'"):
        resolve_scope(config, "other", None)
    with pytest.raises(ConfigError, match="no scope selected"):
        resolve_scope(parse_config({}), None, None)


def test_percentiles_default_to_50_85_95_and_can_be_changed() -> None:
    assert parse_config({}).percentiles == (50, 85, 95)
    assert parse_config(tomllib.loads("[stats]\npercentiles = [50, 80, 95]")).percentiles == (50, 80, 95)


def test_tickets_are_off_without_a_tickets_table() -> None:
    assert parse_config({}).ticket_pattern is None


def test_ticket_pattern_is_a_regular_expression() -> None:
    config = parse_config(tomllib.loads("[tickets]\npattern = '[A-Z][A-Z0-9]+-[0-9]+'"))
    assert config.ticket_pattern.search("fix ABC-12 now").group() == "ABC-12"
