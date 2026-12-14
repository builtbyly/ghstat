from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from datetime import date, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ghstat.events import EventType

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "ghstat" / "config.toml"

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
PRESET_PHASES = ("coding", "pickup", "review", "merge", "total")
SIZE_BUCKETS = ("XS", "S", "M", "L", "XL")
DEFAULT_THRESHOLDS = {"xs": 10, "s": 50, "m": 250, "l": 1000}
DEFAULT_PERCENTILES = (50, 85, 95)
TICKET_PATTERN_EXAMPLE = "[A-Z][A-Z0-9]+-[0-9]+"

_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_PHASE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class WorkingHours:
    timezone: ZoneInfo
    days: frozenset[int]
    start: time
    end: time
    holidays: frozenset[date]


@dataclass(frozen=True)
class SizeConfig:
    ignore_globs: tuple[str, ...]
    thresholds: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class PhaseDef:
    name: str
    from_event: EventType
    to_event: EventType


@dataclass(frozen=True)
class Scope:
    name: str
    repos: tuple[str, ...]
    members: frozenset[str]
    github_team: str | None

    @property
    def has_team(self) -> bool:
        return bool(self.members) or self.github_team is not None


@dataclass(frozen=True)
class Config:
    default_scope: str | None
    working_hours: WorkingHours
    exclude_logins: frozenset[str]
    size: SizeConfig
    phases: tuple[PhaseDef, ...]
    scopes: dict[str, Scope]
    percentiles: tuple[int, ...] = DEFAULT_PERCENTILES
    areas: dict[str, tuple[str, ...]] = field(default_factory=dict)
    ticket_pattern: re.Pattern[str] | None = None


def load_config(path: Path) -> Config:
    if not path.exists():
        return parse_config({})
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: {error}") from error
    return parse_config(data)


def parse_config(data: dict[str, Any]) -> Config:
    top_level = {"default_scope", "working_hours", "exclude", "size", "phases", "scopes", "stats", "areas", "tickets"}
    _check_keys(data, top_level, "config")
    scopes = {name: _parse_scope(name, table) for name, table in _table(data, "scopes").items()}
    default_scope = data.get("default_scope")
    if default_scope is not None and default_scope not in scopes:
        raise ConfigError(f"default_scope {default_scope!r} is not defined under [scopes]")
    exclude = _table(data, "exclude")
    _check_keys(exclude, {"logins"}, "[exclude]")
    return Config(
        default_scope=default_scope,
        working_hours=_parse_working_hours(_table(data, "working_hours")),
        exclude_logins=frozenset(login.lower() for login in _str_list(exclude, "logins", "[exclude]")),
        size=_parse_size(_table(data, "size")),
        phases=tuple(_parse_phase(name, table) for name, table in _table(data, "phases").items()),
        scopes=scopes,
        percentiles=_parse_percentiles(_table(data, "stats")),
        areas=_parse_areas(_table(data, "areas")),
        ticket_pattern=_parse_tickets(data),
    )


def _parse_areas(table: dict[str, Any]) -> dict[str, tuple[str, ...]]:
    areas = {}
    for name in table:
        globs = _str_list(table, name, "[areas]")
        if not globs:
            raise ConfigError(f"[areas] {name} needs at least one path glob, like [\"services/gateway/**\"]")
        areas[name] = tuple(globs)
    return areas


def _parse_tickets(data: dict[str, Any]) -> re.Pattern[str] | None:
    """The pattern of a ticket key, or None without a [tickets] table: the ticket columns and commands are off."""
    if "tickets" not in data:
        return None
    where = "[tickets]"
    table = _table(data, "tickets")
    _check_keys(table, {"pattern"}, where)
    if "pattern" not in table:
        raise ConfigError(f"{where} needs a pattern, such as pattern = {TICKET_PATTERN_EXAMPLE!r}")
    pattern = table["pattern"]
    if not isinstance(pattern, str) or not pattern:
        raise ConfigError(f"{where} pattern must be a regular expression in quotes, such as {TICKET_PATTERN_EXAMPLE!r}")
    try:
        return re.compile(pattern)
    except re.error as error:
        raise ConfigError(f"{where} pattern is not a valid regular expression: {error}") from None


def _parse_percentiles(table: dict[str, Any]) -> tuple[int, ...]:
    where = "[stats]"
    _check_keys(table, {"percentiles"}, where)
    values = table.get("percentiles", list(DEFAULT_PERCENTILES))
    valid = (
        isinstance(values, list)
        and 1 <= len(values) <= 4
        and all(isinstance(value, int) and not isinstance(value, bool) and 0 < value < 100 for value in values)
        and values == sorted(set(values))
    )
    if not valid:
        raise ConfigError(
            f"{where} percentiles must be 1 to 4 increasing whole numbers between 1 and 99, like [50, 85, 95]"
        )
    return tuple(values)


def parse_event(value: str, where: str) -> EventType:
    try:
        return EventType(value)
    except ValueError:
        names = ", ".join(event.value for event in EventType)
        raise ConfigError(f"{where}: unknown event {value!r}; expected one of {names}") from None


def adhoc_scope(repo: str) -> Scope:
    if not _REPO.fullmatch(repo):
        raise ConfigError(f"--repo {repo!r}: expected owner/name")
    return Scope(name=repo, repos=(repo,), members=frozenset(), github_team=None)


def resolve_scope(config: Config, scope_name: str | None, repo: str | None) -> Scope:
    if scope_name and repo:
        raise ConfigError("pass either --scope or --repo, not both")
    if repo:
        return adhoc_scope(repo)
    name = scope_name or config.default_scope
    if name is None:
        raise ConfigError("no scope selected: pass --scope NAME or --repo owner/name, or set default_scope")
    if name not in config.scopes:
        known = ", ".join(sorted(config.scopes)) or "none"
        raise ConfigError(f"unknown scope {name!r}; defined scopes: {known}")
    return config.scopes[name]


def _parse_working_hours(table: dict[str, Any]) -> WorkingHours:
    where = "[working_hours]"
    _check_keys(table, {"timezone", "days", "start", "end", "holidays"}, where)
    zone_name = table.get("timezone", "UTC")
    try:
        zone = ZoneInfo(zone_name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ConfigError(f"{where}: unknown timezone {zone_name!r}") from None
    days = _str_list(table, "days", where, default=list(WEEKDAYS[:5]))
    unknown_days = [day for day in days if day.lower() not in WEEKDAYS]
    if unknown_days:
        raise ConfigError(f"{where}: unknown days {unknown_days}; use {', '.join(WEEKDAYS)}")
    start = _parse_time(table.get("start", "09:00"), f"{where} start")
    end = _parse_time(table.get("end", "18:00"), f"{where} end")
    if end <= start:
        raise ConfigError(f"{where}: end {end:%H:%M} must be after start {start:%H:%M}")
    holidays = frozenset(_parse_date(value, f"{where} holidays") for value in table.get("holidays", []))
    return WorkingHours(
        timezone=zone,
        days=frozenset(WEEKDAYS.index(day.lower()) for day in days),
        start=start,
        end=end,
        holidays=holidays,
    )


def _parse_size(table: dict[str, Any]) -> SizeConfig:
    where = "[size]"
    _check_keys(table, {"ignore_globs", "thresholds"}, where)
    raw = table.get("thresholds", {})
    if not isinstance(raw, dict):
        raise ConfigError(f"{where} thresholds must be a table like {{ xs = 10, s = 50, m = 250, l = 1000 }}")
    _check_keys(raw, set(DEFAULT_THRESHOLDS), f"{where} thresholds")
    merged = {**DEFAULT_THRESHOLDS, **raw}
    limits = [merged[key] for key in DEFAULT_THRESHOLDS]
    if not all(isinstance(limit, int) and limit > 0 for limit in limits):
        raise ConfigError(f"{where} thresholds must be positive integers")
    if limits != sorted(set(limits)):
        raise ConfigError(f"{where} thresholds must increase strictly: xs < s < m < l")
    return SizeConfig(
        ignore_globs=tuple(_str_list(table, "ignore_globs", where)),
        thresholds=tuple(zip(SIZE_BUCKETS, limits)),
    )


def _parse_phase(name: str, table: Any) -> PhaseDef:
    where = f"[phases.{name}]"
    if not _PHASE_NAME.fullmatch(name):
        raise ConfigError(f"{where}: phase names use letters, digits and underscores")
    if name in PRESET_PHASES:
        raise ConfigError(f"{where}: {name!r} is a preset phase name")
    if not isinstance(table, dict):
        raise ConfigError(f"{where} must be a table with from and to")
    _check_keys(table, {"from", "to"}, where)
    if "from" not in table or "to" not in table:
        raise ConfigError(f"{where} needs both from and to")
    return PhaseDef(name, parse_event(table["from"], f"{where} from"), parse_event(table["to"], f"{where} to"))


def _parse_scope(name: str, table: Any) -> Scope:
    where = f"[scopes.{name}]"
    if not isinstance(table, dict):
        raise ConfigError(f"{where} must be a table")
    _check_keys(table, {"repos", "members", "github_team"}, where)
    repos = _str_list(table, "repos", where)
    if not repos:
        raise ConfigError(f"{where} needs at least one repo")
    bad = [repo for repo in repos if not _REPO.fullmatch(repo)]
    if bad:
        raise ConfigError(f"{where}: repos must be owner/name, got {bad}")
    team = table.get("github_team")
    if team is not None and (not isinstance(team, str) or not _REPO.fullmatch(team)):
        raise ConfigError(f"{where}: github_team must be org/team-slug")
    return Scope(
        name=name,
        repos=tuple(repos),
        members=frozenset(login.lower() for login in _str_list(table, "members", where)),
        github_team=team,
    )


def _table(data: dict[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{key}] must be a table")
    return value


def _str_list(table: dict[str, Any], key: str, where: str, default: list[str] | None = None) -> list[str]:
    value = table.get(key, default if default is not None else [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{where} {key} must be a list of strings")
    return value


def _check_keys(table: dict[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise ConfigError(f"{where}: unknown keys {unknown}")


def _parse_time(value: Any, where: str) -> time:
    if isinstance(value, time):
        return value
    try:
        return time.fromisoformat(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{where}: expected HH:MM, got {value!r}") from None


def _parse_date(value: Any, where: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{where}: expected YYYY-MM-DD, got {value!r}") from None
