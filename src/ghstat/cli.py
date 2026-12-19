import shutil
import time as time_module
from collections import Counter
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Optional
from zoneinfo import ZoneInfo

import typer
from typer.core import TyperGroup
from rich.console import Console
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    ProgressColumn,
    SpinnerColumn,
    Task,
    TextColumn,
    TimeElapsedColumn,
)
from rich.text import Text

from ghstat import db, forecast as forecasting, github
from ghstat.analysis import REVIEW_ROUNDS, Options, PrMetrics, duration_samples, measure_pr, select_records
from ghstat.anonymize import Anonymizer
from ghstat.config import (
    DEFAULT_CONFIG_PATH,
    SIZE_BUCKETS,
    TICKET_PATTERN_EXAMPLE,
    WEEKDAYS,
    Config,
    ConfigError,
    PhaseDef,
    Scope,
    load_config,
    parse_event,
    resolve_scope,
)
from ghstat.normalize import PullRequestRecord, normalize
from ghstat.size import areas_touched
from ghstat.output import SMALL_N, OutputFormat, render
from ghstat.since import SinceError, parse_since
from ghstat.stats import (
    OpenSpan,
    ReviewEntry,
    distribution,
    reviewer_summary,
    stat_columns,
    summarize,
    weekly_throughput,
)
from ghstat.style import error, warn
from ghstat.tickets import NO_TICKET, ticket_order
from ghstat.topics import TOPICS, styled

# Boxed, colored help reads well in a wide terminal; in a narrow one its equal-width columns squeeze the
# descriptions, so plain help takes over below this width.
WIDE_HELP = shutil.get_terminal_size((160, 24)).columns >= 100


def _section(name: str) -> str:
    """A config section name such as [scopes] in help text, escaped when Rich would read it as markup."""
    return f"\\[{name}]" if WIDE_HELP else f"[{name}]"


class _Group(TyperGroup):
    """Accept `ghstat COMMAND help` as well as `ghstat help COMMAND`: people try both orders."""

    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
        if len(args) == 2 and args[1] == "help" and args[0] in self.commands and args[0] != "help":
            args = [args[0], "--help"]
        return super().parse_args(ctx, args)


app = typer.Typer(
    cls=_Group,
    rich_markup_mode="rich" if WIDE_HELP else None,
    no_args_is_help=True,
    add_completion=False,
    help="Measure how pull requests move through review.",
    epilog="Explain the terms: ghstat help phases · events · stats · forecast",
)

FIRST_SYNC_SINCE = "12m"
DEFAULT_REPORT_SINCE = "12m"
PRESET_ORDER = ("coding", "pickup", "review", "merge")
STATS_TERMS = [("pXX", "XX% of PRs took at most this long"), ("n", "PRs counted")]
TERMS = "Terms: ghstat help phases · events · stats"


def _legend(terms: Sequence[tuple[str, str]], command: str, *more: str) -> str:
    """The notes under a table: an aligned list of its terms, then where to learn more, each line within 60 columns."""
    width = max(len(term) for term, _ in terms) + 2
    lines = [f"{term:<{width}}{meaning}" for term, meaning in terms]
    return "\n".join([*lines, "", f"How to use: ghstat {command} help", *more])
PRESET_DESCRIPTIONS = {
    "coding": "first_commit -> first ready_for_review (plus time back in draft)",
    "pickup": "first ready_for_review -> first_review (minus time back in draft)",
    "review": "first_review -> last approved before merged (minus time back in draft)",
    "merge": "last approved before merged -> merged",
    "total": "first_commit -> merged",
}


class GroupBy(StrEnum):
    WEEK = "week"
    REPO = "repo"
    SIZE = "size"
    AUTHOR = "author"
    AREA = "area"
    TICKET = "ticket"


ScopeOption = Annotated[
    Optional[str], typer.Option(
        "--scope",
        metavar="NAME",
        help=f"A {_section('scopes')} name from the config; default: default_scope.",
    )
]
RepoOption = Annotated[
    Optional[str], typer.Option(
        "--repo",
        metavar="OWNER/NAME",
        help="One repository, owner/name, all authors; instead of --scope.",
    )
]
SinceOption = Annotated[
    Optional[str],
    typer.Option(
        "--since", metavar="WHEN",
        help="A date (2026-01-01), days or weeks (90d, 6w), or 3m, 6m, 12m, 1y; default: as far back as synced.",
    ),
]
UntilOption = Annotated[
    Optional[str],
    typer.Option(
        "--until",
        metavar="WHEN",
        help="Last day to count, same forms as --since (2026-12-09, or 2w ago); default: today.",
    ),
]
AreaOption = Annotated[
    Optional[str],
    typer.Option(
        "--area",
        metavar="NAME",
        help=f"An {_section('areas')} name from the config: only pull requests that touch it.",
    ),
]
CalendarOption = Annotated[
    bool, typer.Option("--calendar", help="Count clock time, nights and weekends included, not working hours.")
]
StackedOption = Annotated[
    bool,
    typer.Option(
        "--include-stacked",
        help="Count stacked pull requests (based on another PR's branch) in pickup and review; left out by default.",
    ),
]
FormatOption = Annotated[OutputFormat, typer.Option("--format", metavar="table|json|csv", help="table, json or csv.")]
JsonOption = Annotated[bool, typer.Option("--json", help="Same as --format json.")]
AnonymizeOption = Annotated[bool, typer.Option("--anonymize", help="Replace GitHub logins with stable aliases.")]
FromOption = Annotated[
    Optional[str],
    typer.Option(
        "--from",
        metavar="EVENT",
        help="Measure from this event instead of the phases, such as opened; ghstat help events.",
    ),
]
ToOption = Annotated[
    Optional[str], typer.Option(
        "--to",
        metavar="EVENT",
        help="Measure to this event, such as merged; goes with --from.",
    )
]


@dataclass(frozen=True)
class Paths:
    database: Path
    config: Path


@dataclass(frozen=True)
class Run:
    config: Config
    scope: Scope
    options: Options
    metrics: list[PrMetrics]
    since: datetime
    since_date: date
    now: datetime
    anonymizer: Anonymizer | None
    until: datetime | None = None
    until_date: date | None = None
    covered_date: date | None = None
    unmatched_areas: tuple[str, ...] = ()

    def warn_unmatched(self, areas: Sequence[str]) -> None:
        """Warn about areas whose globs match no changed file in the synced pull requests: usually a typo."""
        for name in areas:
            if name in self.unmatched_areas:
                globs = ", ".join(self.config.areas[name])
                warn(
                    f"area {name!r} ({globs}) matches no changed file in the synced pull requests; "
                    "globs are case-sensitive"
                )

    def need_tickets(self, what: str) -> None:
        if self.config.ticket_pattern is None:
            raise ConfigError(
                f"{what} needs a [tickets] table in the config that says what a ticket key looks like, "
                f"such as pattern = '{TICKET_PATTERN_EXAMPLE}'"
            )

    def warn_missing_branches(self) -> None:
        """Warn about pull requests of the period stored without a branch name: a key only there is not found."""
        missing = sum(
            item.record.pr.head_ref is None and item.last_activity >= self.since and item.record.pr.created_at < self.end
            for item in self.metrics
        )
        if missing:
            subject = "pull request was" if missing == 1 else "pull requests were"
            warn(
                f"{missing} {subject} synced before ghstat stored branch names, so only the title is searched for "
                f"a ticket; run `ghstat sync --since {self.since_date}` to fetch the branch names"
            )

    @property
    def window(self) -> str:
        """The reported period for titles: "since 2026-08-09" or "2026-08-09 to 2026-12-09".

        A --since before the synced data names where the data starts, since nothing earlier is counted.
        """
        start = max(self.since_date, self.covered_date or self.since_date)
        if self.until_date is None:
            return f"since {start}"
        return f"{start} to {self.until_date}"

    @property
    def end(self) -> datetime:
        """The end of the reported period: the start of the day after --until, or now."""
        return self.until if self.until is not None else self.now

    def local(self, moment: datetime | None) -> datetime | None:
        zone = self.config.working_hours.timezone
        return moment.astimezone(zone).replace(tzinfo=None) if moment is not None else None

    def emit(
        self,
        rows: list[dict[str, Any]],
        columns: Sequence[str],
        fmt: OutputFormat,
        title: str,
        *,
        table_columns: Sequence[str] | None = None,
        flex: str | None = None,
        optional: Sequence[str] = (),
        legend: str | None = None,
        answer: Sequence[str] = (),
    ) -> None:
        if self.anonymizer is not None:
            rows = [self._anonymize(row) for row in rows]
        if answer and fmt is OutputFormat.CSV:
            # CSV stays parseable on stdout; the answer is for the person running it.
            typer.echo("\n".join(answer), err=True)
        # render() already decides whether to style the table, so echo must not strip it again.
        typer.echo(
            render(
                rows, columns, fmt, title,
                table_columns=table_columns, flex=flex, optional=optional, legend=legend, answer=answer,
            ),
            color=True,
        )

    def _anonymize(self, row: dict[str, Any]) -> dict[str, Any]:
        anonymized = dict(row)
        for role in ("author", "reviewer"):
            if role in anonymized:
                anonymized[role] = self.anonymizer.alias(role, anonymized[role])
        return anonymized


def now() -> datetime:
    return datetime.now(timezone.utc)


def github_client() -> github.GraphQLClient:
    return github.GraphQLClient(github.gh_token(), on_wait=_report_wait)


DETAIL_WORKERS = 4
_status = Console(stderr=True)


def _report_wait(reason: str, seconds: float) -> None:
    _status.print(f"  {reason}; waiting {seconds:.0f}s")


@app.callback()
def main(
    ctx: typer.Context,
    database: Annotated[
        Path, typer.Option("--db", metavar="FILE", envvar="GHSTAT_DB", help="DuckDB database file.")
    ] = db.DEFAULT_DB_PATH,
    config: Annotated[
        Path, typer.Option("--config", metavar="FILE", envvar="GHSTAT_CONFIG", help="Configuration file.")
    ] = DEFAULT_CONFIG_PATH,
) -> None:
    ctx.obj = Paths(database=database, config=config)


@app.command(short_help="Fetch or update pull requests.")
def sync(
    ctx: typer.Context,
    scope: ScopeOption = None,
    repo: RepoOption = None,
    since: Annotated[
        Optional[str],
        typer.Option(
            "--since", metavar="WHEN",
            help="Fetch pull requests updated since: a date (2026-01-01), 90d, 6w, 3m, 6m, 12m or 1y; "
            "default: since the last sync, or 12m the first time.",
        ),
    ] = None,
) -> None:
    """Fetch or update the pull requests of a scope.

    \b
    Examples
      ghstat sync
      ghstat sync --scope repo
      ghstat sync --since 6m        refetch further back
    """
    paths: Paths = ctx.obj
    with _user_errors():
        config = load_config(paths.config)
        target = resolve_scope(config, scope, repo)
        zone = config.working_hours.timezone
        today = now().astimezone(zone).date()
        explicit = _start_of(parse_since(since, today), zone) if since else None
        first_sync = _start_of(parse_since(FIRST_SYNC_SINCE, today), zone)
        client = github_client()
        with closing(client), closing(db.open_write(paths.database)) as connection:
            for name in target.repos:
                started = now()
                clock = time_module.monotonic()
                cutoff = explicit or db.last_synced(connection, name) or first_sync
                branch = github.default_branch(client, name)
                fetched, listed = _sync_repo(
                    client, connection, name, branch, cutoff, need_branch=config.ticket_pattern is not None
                )
                db.mark_synced(connection, name, branch, started, cutoff)
                took = time_module.monotonic() - clock
                typer.echo(_sync_summary(name, listed, fetched, cutoff.astimezone(zone), took))
            if target.github_team:
                members = github.team_members(client, target.github_team)
                db.replace_team_members(connection, target.github_team, members)
                typer.echo(f"{target.github_team}: {len(members)} team members")


def _covered_date(coverage: dict[str, datetime | None], zone: ZoneInfo) -> date | None:
    """The first day that every repository's synced data covers, or None when one has no recorded coverage."""
    known = [start for start in coverage.values() if start is not None]
    return max(known).astimezone(zone).date() if len(known) == len(coverage) and known else None


def _report_since(since: str | None, coverage: dict[str, datetime | None], today: date, zone: ZoneInfo) -> date:
    covered = _covered_date(coverage, zone)
    if since is None:
        return covered or parse_since(DEFAULT_REPORT_SINCE, today)
    since_date = parse_since(since, today)
    if covered and since_date < covered:
        warn(
            f"--since {since_date} is before the synced data, which starts {covered}; "
            f"run `ghstat sync --since {since}` to fetch the rest"
        )
    return since_date


def _output_format(fmt: OutputFormat, as_json: bool) -> OutputFormat:
    if as_json and fmt not in (OutputFormat.TABLE, OutputFormat.JSON):
        raise ConfigError(f"--json and --format {fmt.value} disagree; pick one")
    return OutputFormat.JSON if as_json else fmt


def _sync_summary(repo: str, listed: int, fetched: int, cutoff: datetime, seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    took = f"{minutes}m {rest}s" if minutes else f"{rest}s"
    if not fetched:
        checked = f", {listed} checked" if listed else ""
        return f"{repo}: up to date{checked} ({took})"
    return (
        f"{repo}: {fetched} fetched, {listed - fetched} skipped of {listed} updated since "
        f"{cutoff:%Y-%m-%d %H:%M %Z} ({took})"
    )


def _average_rate(task: Task) -> float | None:
    elapsed = task.elapsed or 0
    return task.completed / elapsed if task.total and task.completed and elapsed >= 2 else None


class RateColumn(ProgressColumn):
    def render(self, task: Task) -> Text:
        rate = _average_rate(task)
        return Text(f"{rate:.0f} PRs/s" if rate else "", style="progress.data.speed")


class TimeLeftColumn(ProgressColumn):
    def render(self, task: Task) -> Text:
        rate = _average_rate(task)
        if rate is None or task.total is None:
            return Text("")
        minutes, seconds = divmod(round((task.total - task.completed) / rate), 60)
        left = f"{minutes}m {seconds}s" if minutes else f"{seconds}s"
        return Text(f"{left} left", style="progress.remaining")


def _sync_repo(
    client: github.GraphQLClient, connection: Any, repo: str, branch: str, cutoff: datetime, need_branch: bool = False
) -> tuple[int, int]:
    # Ticket keys are read from branch names, so pull requests stored without one are fetched again.
    stored = db.stored_updates(connection, repo, with_branch_only=need_branch)
    with Progress(
        SpinnerColumn(),
        TextColumn("{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        RateColumn(),
        TimeElapsedColumn(),
        TimeLeftColumn(),
        console=_status,
        transient=True,
        disable=not _status.is_terminal,
    ) as progress:
        label = repo.rsplit("/", 1)[-1]
        listing = progress.add_task(f"{label}: listing", total=None)
        listed: list[github.Listing] = []
        for page in github.list_pull_requests(client, repo, cutoff):
            listed.extend(page)
            progress.update(listing, completed=len(listed))
        progress.remove_task(listing)
        wanted = [pr.id for pr in listed if pr.active_since(cutoff) and stored.get(pr.number) != pr.updated_at]
        details = progress.add_task(f"{label}: fetching", total=len(wanted))
        batches = [wanted[i : i + github.DETAILS_BATCH_SIZE] for i in range(0, len(wanted), github.DETAILS_BATCH_SIZE)]
        with ThreadPoolExecutor(DETAIL_WORKERS) as pool:
            for done in as_completed([pool.submit(github.fetch_details, client, batch) for batch in batches]):
                page = done.result()
                db.upsert_prs(connection, [(normalize(raw, repo, branch), raw) for raw in page])
                progress.advance(details, len(page))
    return len(wanted), len(listed)


@app.command("cycle-time", short_help="How long each phase takes.")
def cycle_time(
    ctx: typer.Context,
    scope: ScopeOption = None,
    repo: RepoOption = None,
    since: SinceOption = None,
    until: UntilOption = None,
    area: AreaOption = None,
    calendar: CalendarOption = False,
    include_stacked: StackedOption = False,
    fmt: FormatOption = OutputFormat.TABLE,
    as_json: JsonOption = False,
    anonymize: AnonymizeOption = False,
    group_by: Annotated[
        Optional[GroupBy],
        typer.Option(
            "--group-by",
            metavar="week|repo|size|author|area|ticket",
            help="One block of rows per week, repo, size, author, area or ticket.",
        ),
    ] = None,
    from_event: FromOption = None,
    to_event: ToOption = None,
) -> None:
    """How long each phase takes: n, mean and percentiles per phase, plus review rounds.

    \b
    coding          first commit → ready for review
    pickup          ready for review → first review
    review          first review → last approval
    merge           last approval → merged
    total           first commit → merged
    review_rounds   reviews that sent the work back

    \b
    Examples
      ghstat cycle-time
      ghstat cycle-time --group-by week       the trend
      ghstat cycle-time --area gateway --since 3m
      ghstat cycle-time --scope repo          everyone
      ghstat cycle-time --from opened --to merged
                         any two events: ghstat help events

    \b
    Terms: ghstat help phases, events, stats.
    """
    with _user_errors():
        fmt = _output_format(fmt, as_json)
        adhoc = _adhoc_phase(from_event, to_event)
        run = _prepare(
            ctx, scope, repo, since, until, area, calendar, include_stacked, anonymize, adhoc,
            group_by_area=group_by is GroupBy.AREA,
        )
        names = [adhoc.name] if adhoc else [*run.options.phase_names, REVIEW_ROUNDS]
        _emit_durations(run, names, group_by.value if group_by else None, fmt, "Cycle time", "cycle-time")


@app.command(short_help="Phase durations by PR size.")
def size(
    ctx: typer.Context,
    scope: ScopeOption = None,
    repo: RepoOption = None,
    since: SinceOption = None,
    until: UntilOption = None,
    area: AreaOption = None,
    calendar: CalendarOption = False,
    include_stacked: StackedOption = False,
    fmt: FormatOption = OutputFormat.TABLE,
    as_json: JsonOption = False,
) -> None:
    """Phase durations by size bucket: do small PRs move faster?

    \b
    Examples
      ghstat size
      ghstat size --scope repo --since 6m
    """
    with _user_errors():
        fmt = _output_format(fmt, as_json)
        run = _prepare(ctx, scope, repo, since, until, area, calendar, include_stacked, False, None)
        names = [*run.options.phase_names, REVIEW_ROUNDS]
        if fmt is not OutputFormat.TABLE:
            _emit_durations(run, names, GroupBy.SIZE.value, fmt, "Size", "size")
            return
        percentiles = run.config.percentiles
        typical = 50 if 50 in percentiles else percentiles[0]
        samples = duration_samples(run.metrics, names, run.since, run.options, run.until)
        rows = summarize(samples, GroupBy.SIZE.value, names, percentiles)
        clock = "calendar" if run.options.calendar else "working"
        run.emit(
            _size_rows(rows, names, run.options.size.thresholds, f"p{typical}"),
            ["size", "lines", "n", *names],
            fmt,
            f"Typical PR by size (p{typical}, {clock} hours, {run.window})",
            optional=[name for name in names if name not in PRESET_ORDER and name != "total"],
            legend=_legend(
                [("lines", "added + deleted, without size.ignore_globs"), ("n", "PRs in the bucket")], "size", TERMS
            ),
        )


@app.command(short_help="PRs merged per week, and open PRs.")
def throughput(
    ctx: typer.Context,
    scope: ScopeOption = None,
    repo: RepoOption = None,
    since: SinceOption = None,
    until: UntilOption = None,
    area: AreaOption = None,
    fmt: FormatOption = OutputFormat.TABLE,
    as_json: JsonOption = False,
) -> None:
    """Pull requests merged per week, and open pull requests (WIP) at the end of each week.

    \b
    Examples
      ghstat throughput
      ghstat throughput --area gateway --since 2026-08-09
                        --until 2026-12-09
    """
    with _user_errors():
        fmt = _output_format(fmt, as_json)
        run = _prepare(ctx, scope, repo, since, until, area, False, False, False, None)
        spans = []
        for item in run.metrics:
            pr = item.record.pr
            if pr.created_at >= run.end:
                continue
            merged = pr.merged_at if pr.merged_at and pr.merged_at < run.end else None
            ended = pr.merged_at or (pr.closed_at if pr.state == "CLOSED" else None)
            ended = ended if ended and ended < run.end else None
            spans.append(OpenSpan(run.local(pr.created_at), run.local(merged), run.local(ended)))
        rows = weekly_throughput(spans, run.since_date, run.local(run.end))
        run.emit(
            rows,
            ["week", "merged", "wip"],
            fmt,
            f"Throughput (PRs per week, {run.window})",
            legend=_legend(
                [("merged", "PRs merged that week"), ("wip", "PRs open at the end of the week")],
                "throughput",
                "Forecast from it: ghstat help forecast",
            ),
        )


@app.command(short_help="When the remaining PRs likely merge.")
def forecast(
    ctx: typer.Context,
    counts: Annotated[
        Optional[list[int]],
        typer.Argument(
            metavar="PRS_LEFT",
            help="How many pull requests are still to merge; one or more numbers, such as 46 62.",
        ),
    ] = None,
    by: Annotated[
        Optional[str],
        typer.Option(
            "--by",
            metavar="DATE",
            help="A deadline, 2027-03-12: how many merge by then, or with counts, the chance.",
        ),
    ] = None,
    start: Annotated[
        Optional[str], typer.Option(
            "--start",
            metavar="DATE",
            help="First day of the forecast, 2027-01-11; default: today.",
        )
    ] = None,
    scope: ScopeOption = None,
    repo: RepoOption = None,
    since: SinceOption = None,
    until: UntilOption = None,
    area: AreaOption = None,
    fmt: FormatOption = OutputFormat.TABLE,
    as_json: JsonOption = False,
) -> None:
    """When will the PRs still to merge be done? Forecast from your weekly merge history.

    \b
    PRS_LEFT is how many pull requests are still to merge.
    Give one or more numbers, a deadline with --by, or both.

    \b
    Examples
      ghstat forecast 46 62
          when will the next 46 PRs merge? And the next 62?
      ghstat forecast --by 2027-03-12
          how many PRs merge by that date?
      ghstat forecast 46 --by 2027-03-12
          how likely are 46 PRs by that date?
      ghstat forecast 46 62 --scope team --start 2027-01-11
          the team's history, starting after the holidays

    \b
    The history and the forecast sit on either side of today:
    ─────── past ────────── today ────────── future ──────▶
    --since ······· --until   │   --start ·········· --by
    the weeks it learns from  │   the weeks it plays out

    \b
    How it works: ghstat help forecast.
    """
    with _user_errors():
        fmt = _output_format(fmt, as_json)
        if not counts and by is None:
            raise ConfigError(
                "give a number of pull requests (ghstat forecast 46), a deadline (--by 2027-03-12), or both"
            )
        if counts and min(counts) < 1:
            raise ConfigError("the number of pull requests must be at least 1")
        run = _prepare(ctx, scope, repo, since, until, area, False, False, False, None)
        today = run.now.astimezone(run.config.working_hours.timezone).date()
        if run.until_date is not None and run.until_date > today:
            raise ConfigError(
                f"--until {run.until_date} is after today: it ends the history the forecast learns from;"
                f" for a deadline, use --by {run.until_date}"
            )
        first_day = _parse_day(start, "--start") if start else today
        merged = [run.local(item.record.pr.merged_at) for item in run.metrics if item.record.pr.merged_at]
        # Weeks before the synced data, or after today, would read as weeks with no merges.
        history_end = min(run.end, run.now)
        merged = [moment for moment in merged if run.local(run.since) <= moment < run.local(history_end)]
        history_start = max(run.since_date, run.covered_date or run.since_date)
        weekly = forecasting.weekly_history(merged, history_start, run.local(history_end).date())
        history = list(weekly.values())
        levels = run.config.percentiles
        rows: list[dict[str, Any]]
        answer: list[str] = []
        caveats = [_history_note(weekly)]
        if len(history) < 8:
            caveats.append(f"only {len(history)} weeks of history: a rough forecast")
        if by is None:
            rows = []
            for count in counts or []:
                needed = forecasting.weeks_to_finish(history, count)

                def done_by(level: int) -> date:
                    return first_day + timedelta(days=7 * forecasting.at_confidence_high(needed, level) - 1)

                for level in levels:
                    weeks = forecasting.at_confidence_high(needed, level)
                    rows.append({"prs": count, "chance_pct": level, "weeks": weeks, "done_by": done_by(level)})
                answer.append(f"{count} PRs: 50% by {done_by(50)}, {COMMIT_LEVEL}% by {done_by(COMMIT_LEVEL)}")
            columns = ["prs", "chance_pct", "weeks", "done_by"]
            title = f"Forecast: when the PRs are merged (from {first_day})"
            meaning = "share of 10,000 futures done by then"
        else:
            deadline = _parse_day(by, "--by")
            days = (deadline - first_day).days + 1
            weeks, left_out = divmod(days, 7)
            if weeks < 1:
                raise ConfigError(f"--by {deadline} leaves no full week after the start, {first_day}")
            if left_out:
                caveats.append(
                    f"--by: {weeks} whole weeks; the last {left_out} day{'s' if left_out > 1 else ''} are left out"
                )
            done = forecasting.done_within(history, weeks)
            if counts:
                rows = [
                    {"prs": count, "by": deadline, "weeks": weeks,
                     "chance_pct": round(100 * sum(value >= count for value in done) / len(done))}
                    for count in counts
                ]
                answer = [
                    f"{_verdict(row['chance_pct'])} for {deadline}: {row['chance_pct']}% chance of all {row['prs']}"
                    for row in rows
                ]
                columns = ["prs", "by", "weeks", "chance_pct"]
                title = f"Forecast: chance of merging by {deadline} (from {first_day})"
                meaning = "share of 10,000 futures that merge them all"
            else:
                rows = [
                    {"chance_pct": level, "weeks": weeks, "prs": forecasting.at_confidence_low(done, level)}
                    for level in levels
                ]
                columns = ["chance_pct", "weeks", "prs"]
                title = f"Forecast: PRs merged by {deadline} (from {first_day})"
                at_least = forecasting.at_confidence_low(done, COMMIT_LEVEL)
                answer = [f"By {deadline}: {COMMIT_LEVEL}% sure of at least {at_least} merged"]
                meaning = "share of 10,000 futures with at least that many"
        if counts:
            caveats.append("assumes the work does not grow; it usually does")
        terms = [("chance%", meaning), ("weeks", "full weeks from the start")]
        legend = _legend(terms, "forecast", "How it works: ghstat help forecast")
        run.emit(rows, columns, fmt, title, legend="\n".join([*caveats, "", legend]), answer=answer)


COMMIT_LEVEL = 85  # the chance a forecast's answer line commits to


def _verdict(chance: int) -> str:
    """On track at the commitment level, at risk from even odds, off track below."""
    if chance >= COMMIT_LEVEL:
        return "On track"
    return "At risk" if chance >= 50 else "Off track"


def _history_note(weekly: dict[date, int]) -> str:
    counts = list(weekly.values())
    if not counts:
        return "history: no full week"
    mean = sum(counts) / len(counts)
    spread = f"{min(counts)}-{max(counts)} a week, mean {mean:.1f}"
    return f"history: {len(counts)} weeks from {min(weekly)}, {spread}"


def _parse_day(value: str, option: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ConfigError(f"{option} {value!r}: use a date such as 2027-01-11") from None


@app.command(short_help="Who reviews, and how fast.")
def reviewers(
    ctx: typer.Context,
    scope: ScopeOption = None,
    repo: RepoOption = None,
    since: SinceOption = None,
    until: UntilOption = None,
    area: AreaOption = None,
    calendar: CalendarOption = False,
    include_stacked: StackedOption = False,
    fmt: FormatOption = OutputFormat.TABLE,
    as_json: JsonOption = False,
    anonymize: AnonymizeOption = False,
) -> None:
    """Reviews per person, pickup time per first reviewer, and the share of the most active reviewers.

    \b
    Examples
      ghstat reviewers --scope repo
      ghstat reviewers --anonymize            to share
    """
    with _user_errors():
        fmt = _output_format(fmt, as_json)
        run = _prepare(ctx, scope, repo, since, until, area, calendar, include_stacked, anonymize, None)
        reviews = [
            ReviewEntry(review.author, item.record.pr.repo, item.record.pr.number)
            for item in run.metrics
            for review in item.reviews
            if run.since <= review.submitted_at < run.end
        ]
        pickups = duration_samples(run.metrics, ["pickup"], run.since, run.options, run.until)
        rows = reviewer_summary(reviews, pickups, run.config.percentiles)
        columns = ["reviewer", "reviews", "prs", "share_pct", "cumulative_pct", "pickup_n"]
        pickup_stats = [f"pickup_{stat}" for stat in stat_columns(run.config.percentiles)[1:]]
        columns += pickup_stats
        shown_percentiles = [f"p{p}" for p in run.config.percentiles[:2]]
        run.emit(
            rows,
            columns,
            fmt,
            f"Reviewers (pickup in {'calendar' if run.options.calendar else 'working'} hours, {run.window})",
            table_columns=[
                "reviewer",
                "reviews",
                "share_pct",
                "cumulative_pct",
                "pickup_n",
                *(f"pickup_{name}" for name in shown_percentiles),
            ],
            flex="reviewer",
            legend=_legend(
                [
                    ("share%", "share of all reviews"),
                    ("cum%", "running total of share%"),
                    (", ".join(["n", *shown_percentiles]), "their pickups as first reviewer"),
                ],
                "reviewers",
                TERMS,
            ),
        )


@app.command(short_help="The PRs behind a number.")
def prs(
    ctx: typer.Context,
    scope: ScopeOption = None,
    repo: RepoOption = None,
    since: SinceOption = None,
    until: UntilOption = None,
    area: AreaOption = None,
    calendar: CalendarOption = False,
    include_stacked: StackedOption = False,
    fmt: FormatOption = OutputFormat.TABLE,
    as_json: JsonOption = False,
    anonymize: AnonymizeOption = False,
    slowest: Annotated[
        Optional[str],
        typer.Option(
            "--slowest",
            metavar="PHASE",
            help="List the slowest in this phase, such as pickup; default: newest first.",
        ),
    ] = None,
    top: Annotated[int, typer.Option("--top", metavar="N", min=1, help="Number of pull requests to list.")] = 20,
    from_event: FromOption = None,
    to_event: ToOption = None,
) -> None:
    """Individual pull requests with their phase durations in hours: the PRs behind a number.

    \b
    Examples
      ghstat prs                              newest first
      ghstat prs --slowest merge --top 5      the outliers
      ghstat prs --area gateway --format csv  all fields
    """
    with _user_errors():
        fmt = _output_format(fmt, as_json)
        adhoc = _adhoc_phase(from_event, to_event)
        run = _prepare(ctx, scope, repo, since, until, area, calendar, include_stacked, anonymize, adhoc)
        names = [*run.options.phase_names, REVIEW_ROUNDS]
        if slowest is not None and slowest not in names:
            raise ConfigError(f"--slowest {slowest!r}: choose one of {', '.join(names)}")
        if slowest is None:
            chosen = [
                item for item in run.metrics if item.last_activity >= run.since and item.record.pr.created_at < run.end
            ]
            chosen.sort(key=lambda item: item.record.pr.created_at, reverse=True)
        else:
            chosen = [
                item
                for item in run.metrics
                if _value(item, slowest) is not None and run.since <= _end(item, slowest) < run.end
            ]
            chosen.sort(key=lambda item: _value(item, slowest), reverse=True)
        rows = [_pr_row(item) for item in chosen[:top]]
        ticket = ["ticket"] if run.config.ticket_pattern else []
        if ticket:
            run.warn_missing_branches()
        columns = ["repo", "number", *ticket, "author", "state", "stacked", "size", "lines", *names, "title", "url"]
        several_authors = len(run.scope.members) != 1 or run.scope.github_team is not None
        table_columns = [
            *(["repo"] if len(run.scope.repos) > 1 else []),
            "number",
            *ticket,
            *(["author"] if several_authors else []),
            "size",
            *(["stacked"] if any(row["stacked"] for row in rows) else []),
            *names,
            "title",
        ]
        extra = [name for name in run.options.phase_names if name not in PRESET_ORDER]
        optional = [
            name for name in ["ticket", *extra, "total", "stacked", REVIEW_ROUNDS, "size", "repo"] if name != slowest
        ]
        run.emit(
            rows,
            columns,
            fmt,
            "Pull requests (durations in hours)",
            table_columns=table_columns,
            flex="title",
            optional=optional,
            legend=_legend(
                [
                    ("-", "not reached yet, left out, or no ticket" if ticket else "not reached yet, or left out"),
                    ("stacked", "based on another PR: skips pickup and review"),
                ],
                "prs",
                TERMS,
            ),
        )


@app.command(short_help="PRs per ticket, to forecast in PRs.")
def tickets(
    ctx: typer.Context,
    scope: ScopeOption = None,
    repo: RepoOption = None,
    since: SinceOption = None,
    until: UntilOption = None,
    area: AreaOption = None,
    fmt: FormatOption = OutputFormat.TABLE,
    as_json: JsonOption = False,
) -> None:
    """How many merged pull requests a ticket takes: turns a number of tickets into a number of PRs.

    \b
    The ticket of a pull request is the first key in its
    title, or else in its branch name. The tickets table in
    the config says what a key looks like, such as ABC-123.

    \b
    Examples
      ghstat tickets
      ghstat tickets --scope team --since 3m
      ghstat tickets --area gateway

    \b
    Then 46 tickets at 3.1 PRs each are 143 PRs to merge:
      ghstat forecast 143

    \b
    More: ghstat help forecast.
    """
    with _user_errors():
        fmt = _output_format(fmt, as_json)
        run = _prepare(ctx, scope, repo, since, until, area, False, False, False, None)
        run.need_tickets("ghstat tickets")
        run.warn_missing_branches()
        merged = [
            item for item in run.metrics if item.record.pr.merged_at and run.since <= item.record.pr.merged_at < run.end
        ]
        per_ticket = Counter(item.ticket for item in merged if item.ticket)
        named = sum(per_ticket.values())
        unnamed = len(merged) - named
        share = round(100 * unnamed / len(merged), 1) if merged else None
        levels = run.config.percentiles
        found = distribution(list(per_ticket.values()), sorted({*levels, COMMIT_LEVEL}))
        row = {
            "tickets": found["n"],
            "prs": named,
            "mean": found["mean"],
            **{f"p{level}": found[f"p{level}"] for level in levels},
            "no_ticket": unnamed,
            "no_ticket_pct": share,
        }
        answer = []
        if per_ticket:
            # The mean, not p50: a count for many tickets is their sum, and the few large tickets carry it.
            answer.append(
                f"Per ticket: {found['mean']:.1f} PRs on average, "
                f"{found[f'p{COMMIT_LEVEL}']:.1f} to be safe (p{COMMIT_LEVEL})"
            )
        if merged:
            answer.append(f"No ticket: {unnamed} of {len(merged)} merged PRs ({share:.1f}%)")
        caveats = []
        if 0 < len(per_ticket) < SMALL_N:
            caveats.append(f"only {len(per_ticket)} ticket{'s' if len(per_ticket) > 1 else ''}: a rough number")
        terms = [
            ("tickets", "keys in the title or branch of merged PRs"),
            ("prs", "merged PRs that name a ticket"),
            ("pXX", "XX% of tickets took at most this many PRs"),
            ("no ticket%", "share of merged PRs that name no ticket"),
        ]
        legend = _legend(terms, "tickets", "Forecast with it: ghstat help forecast")
        run.emit(
            [row],
            list(row),
            fmt,
            f"PRs per ticket (merged PRs, {run.window})",
            optional=["no_ticket", "prs"],
            legend="\n".join([*caveats, *([""] if caveats else []), legend]),
            answer=answer,
        )


@app.command("config", short_help="The resolved configuration.")
def show_config(
    ctx: typer.Context,
    fmt: FormatOption = OutputFormat.TABLE,
    as_json: JsonOption = False,
) -> None:
    """The resolved scopes, teams, areas, phases and working hours.

    \b
    Examples
      ghstat config
      ghstat --config ./config.toml config
    """
    paths: Paths = ctx.obj
    with _user_errors():
        fmt = _output_format(fmt, as_json)
        config = load_config(paths.config)
        synced: dict[str, datetime | None] = {}
        teams: dict[str, frozenset[str] | None] = {}
        if paths.database.exists():
            with closing(db.open_read(paths.database)) as connection:
                synced = db.synced_repos(connection)
                teams = {
                    scope.github_team: db.team_members(connection, scope.github_team)
                    for scope in config.scopes.values()
                    if scope.github_team
                }
        typer.echo(render(_config_rows(config, paths, synced, teams), ["key", "value"], fmt, "Configuration", wrap="value"))


@app.command("help", short_help="Help for a command or a topic.")
def help_command(
    ctx: typer.Context,
    command: Annotated[
        Optional[str], typer.Argument(help="A command such as cycle-time, or a topic: phases, events, stats, forecast.")
    ] = None,
) -> None:
    """Show help for ghstat, for one command, or explain a topic (phases, events, stats, forecast).

    \b
    Examples
      ghstat help cycle-time
      ghstat help phases
    """
    root = ctx.parent
    assert root is not None
    if command is None:
        typer.echo(root.get_help())
        raise typer.Exit()
    if command in TOPICS:
        Console(highlight=False).print(styled(command), end="")
        raise typer.Exit()
    target = root.command.get_command(root, command)
    if target is None:
        topics = ", ".join(TOPICS)
        error(f"no command or topic {command!r}; topics: {topics}; commands: ghstat help")
        raise typer.Exit(1)
    target.make_context(command, ["--help"], parent=root)


def _config_rows(
    config: Config,
    paths: Paths,
    synced: dict[str, datetime | None],
    teams: dict[str, frozenset[str] | None],
) -> list[dict[str, str]]:
    hours = config.working_hours
    rows = {
        "config_file": f"{paths.config}{'' if paths.config.exists() else ' (missing, using defaults)'}",
        "database": str(paths.database),
        "default_scope": config.default_scope or "",
        "working_hours.timezone": hours.timezone.key,
        "working_hours.days": ", ".join(WEEKDAYS[day] for day in sorted(hours.days)),
        "working_hours.hours": f"{hours.start:%H:%M}-{hours.end:%H:%M}",
        "working_hours.holidays": ", ".join(day.isoformat() for day in sorted(hours.holidays)),
        "exclude.logins": ", ".join(sorted(config.exclude_logins)),
        "size.ignore_globs": ", ".join(config.size.ignore_globs),
        "size.thresholds": ", ".join(f"{bucket} < {limit}" for bucket, limit in config.size.thresholds),
        "stats.percentiles": ", ".join(f"p{p}" for p in config.percentiles),
        "tickets.pattern": config.ticket_pattern.pattern if config.ticket_pattern else "not set: ticket columns are off",
    }
    rows.update({f"areas.{name}": ", ".join(globs) for name, globs in config.areas.items()})
    rows.update({f"phases.{name}": text for name, text in PRESET_DESCRIPTIONS.items()})
    rows.update({f"phases.{phase.name}": f"{phase.from_event} -> {phase.to_event}" for phase in config.phases})
    for scope in config.scopes.values():
        rows[f"scopes.{scope.name}.repos"] = ", ".join(scope.repos)
        if scope.members:
            rows[f"scopes.{scope.name}.members"] = ", ".join(sorted(scope.members))
        if scope.github_team:
            members = teams.get(scope.github_team)
            listed = ", ".join(sorted(members)) if members else "not synced yet"
            rows[f"scopes.{scope.name}.github_team"] = f"{scope.github_team}: {listed}"
        if not scope.has_team:
            rows[f"scopes.{scope.name}.team"] = "all authors"
    for repo, synced_at in synced.items():
        rows[f"synced.{repo}"] = f"{synced_at:%Y-%m-%d %H:%M} UTC" if synced_at else "never"
    return [{"key": key, "value": value} for key, value in rows.items()]


def _prepare(
    ctx: typer.Context,
    scope_name: str | None,
    repo: str | None,
    since: str | None,
    until: str | None,
    area: str | None,
    calendar: bool,
    include_stacked: bool,
    anonymize: bool,
    adhoc: PhaseDef | None,
    group_by_area: bool = False,
) -> Run:
    paths: Paths = ctx.obj
    config = load_config(paths.config)
    scope = resolve_scope(config, scope_name, repo)
    zone = config.working_hours.timezone
    moment = now()
    with closing(db.open_read(paths.database)) as connection:
        records = db.load_records(connection, scope.repos)
        team = db.team_members(connection, scope.github_team) if scope.github_team else None
        coverage = db.covered_from(connection, scope.repos)
    today = moment.astimezone(zone).date()
    since_date = _report_since(since, coverage, today, zone)
    until_date = parse_since(until, today) if until else None
    if until_date is not None and until_date < since_date:
        raise ConfigError(f"--until {until_date} is before the start of the period, {since_date}")
    if area is not None and area not in config.areas:
        defined = ", ".join(config.areas) or "none; add an [areas] table to the config"
        raise ConfigError(f"--area {area!r} is not defined; areas: {defined}")
    if scope.github_team and team is None:
        warn(f"members of {scope.github_team} are not synced; run `ghstat sync --scope {scope.name}`")
    options = Options(
        working_hours=config.working_hours,
        calendar=calendar,
        include_stacked=include_stacked,
        size=config.size,
        extra_phases=(*config.phases, *([adhoc] if adhoc else [])),
        areas=config.areas,
        ticket_pattern=config.ticket_pattern,
    )
    metrics = [
        measure_pr(record, options) for record in select_records(records, scope, team or (), config.exclude_logins)
    ]
    if area is not None:
        metrics = [item for item in metrics if area in item.areas]
    unmatched = _unmatched_areas(records, config) if area is not None or group_by_area else ()
    anonymizer = None
    if anonymize:
        anonymizer = Anonymizer(
            {
                "author": [item.record.pr.author for item in metrics],
                "reviewer": [review.author for item in metrics for review in item.reviews],
            }
        )
    until_at = _start_of(until_date + timedelta(days=1), zone) if until_date else None
    since_at = _start_of(since_date, zone)
    run = Run(
        config,
        scope,
        options,
        metrics,
        since_at,
        since_date,
        moment,
        anonymizer,
        until_at,
        until_date,
        _covered_date(coverage, zone),
        unmatched,
    )
    run.warn_unmatched([area] if area is not None else list(config.areas))
    return run


def _unmatched_areas(records: Sequence[PullRequestRecord], config: Config) -> tuple[str, ...]:
    """Areas that no pull request of the synced repositories touches, any author."""
    found = set()
    for record in records:
        found.update(areas_touched(record.files, config.areas, config.size.ignore_globs))
        if len(found) == len(config.areas):
            return ()
    return tuple(name for name in config.areas if name not in found)


def _size_rows(
    rows: list[dict[str, Any]], names: list[str], thresholds: tuple[tuple[str, int], ...], typical: str
) -> list[dict[str, Any]]:
    limits = [limit for _, limit in thresholds]
    ranges = [f"< {limits[0]}"]
    ranges += [f"{low}-{high - 1}" for low, high in zip(limits, limits[1:])]
    ranges += [f"{limits[-1]}+"]
    by_bucket: dict[str, dict[str, Any]] = {
        bucket: {"size": bucket, "lines": lines, "n": 0} for bucket, lines in zip(SIZE_BUCKETS, ranges)
    }
    for row in rows:
        pivot = by_bucket[row["size"]]
        pivot[row["metric"]] = row[typical]
        pivot["n"] = max(pivot["n"], row["n"])
    return list(by_bucket.values())


def _emit_durations(
    run: Run, names: list[str], group_by: str | None, fmt: OutputFormat, title: str, command: str
) -> None:
    samples = duration_samples(
        run.metrics, names, run.since, run.options, run.until, split_areas=group_by == GroupBy.AREA.value
    )
    if group_by == GroupBy.AREA.value and not run.config.areas:
        raise ConfigError("--group-by area needs an [areas] table in the config")
    terms = STATS_TERMS
    if group_by == GroupBy.TICKET.value:
        run.need_tickets("--group-by ticket")
        run.warn_missing_branches()
        terms = [*STATS_TERMS, (NO_TICKET, "PRs that name no ticket")]
    rows = summarize(samples, group_by, names, run.config.percentiles)
    if group_by == GroupBy.TICKET.value:
        # The sort is stable, so each ticket keeps its metrics in order; ABC-2 comes before ABC-10.
        rows.sort(key=lambda row: (row["ticket"] == NO_TICKET, ticket_order(row["ticket"])))
    for row in rows:
        row["unit"] = "count" if row["metric"] == REVIEW_ROUNDS else "hours"
    stats = stat_columns(run.config.percentiles)
    group = [group_by] if group_by else []
    clock = "calendar" if run.options.calendar else "working"
    run.emit(
        rows,
        [*group, "metric", *stats, "unit"],
        fmt,
        f"{title} ({clock} hours, {run.window})",
        optional=["unit", "mean"],
        legend=_legend(terms, command, TERMS),
    )


def _adhoc_phase(from_event: str | None, to_event: str | None) -> PhaseDef | None:
    if from_event is None and to_event is None:
        return None
    if from_event is None or to_event is None:
        raise ConfigError("--from and --to go together")
    start, end = parse_event(from_event, "--from"), parse_event(to_event, "--to")
    return PhaseDef(f"{start}_to_{end}", start, end)


def _value(item: PrMetrics, name: str) -> float | None:
    return item.review_rounds if name == REVIEW_ROUNDS else item.hours.get(name)


def _end(item: PrMetrics, name: str) -> datetime:
    if name == REVIEW_ROUNDS:
        return item.record.pr.merged_at
    return item.phases[name].end


def _pr_row(item: PrMetrics) -> dict[str, Any]:
    pr = item.record.pr
    row: dict[str, Any] = {
        "repo": pr.repo,
        "number": pr.number,
        "author": pr.author,
        "state": pr.state.lower(),
        "ticket": item.ticket,
        "stacked": pr.stacked,
        "size": item.size,
        "lines": item.lines,
        "title": pr.title,
        "url": pr.url,
        REVIEW_ROUNDS: item.review_rounds,
    }
    row.update({name: None if hours is None else round(hours, 2) for name, hours in item.hours.items()})
    return row


def _start_of(day: date, zone: ZoneInfo) -> datetime:
    return datetime.combine(day, time(0), tzinfo=zone).astimezone(timezone.utc)


@contextmanager
def _user_errors() -> Iterator[None]:
    try:
        yield
    except (ConfigError, SinceError, db.DatabaseError, github.GitHubError, forecasting.ForecastError) as failure:
        error(str(failure))
        raise typer.Exit(1) from None
