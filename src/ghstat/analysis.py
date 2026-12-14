from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial

from ghstat.bots import is_bot
from ghstat.config import PRESET_PHASES, SIZE_BUCKETS, PhaseDef, Scope, SizeConfig, WorkingHours
from ghstat.normalize import PullRequestRecord, Review, counted_reviews
from ghstat.phases import Measure, PhaseValue, adhoc_phase, preset_phases, review_rounds
from ghstat.size import areas_touched, size_bucket, size_lines
from ghstat.stats import Sample
from ghstat.tickets import NO_TICKET, ticket_key
from ghstat.workhours import calendar_duration, working_duration

REVIEW_ROUNDS = "review_rounds"
STACK_SENSITIVE = frozenset({"pickup", "review"})
NO_AREA = "other"
_HOUR = timedelta(hours=1)


@dataclass(frozen=True)
class Options:
    working_hours: WorkingHours
    calendar: bool
    include_stacked: bool
    size: SizeConfig
    extra_phases: tuple[PhaseDef, ...]
    areas: dict[str, tuple[str, ...]] = field(default_factory=dict)
    ticket_pattern: re.Pattern[str] | None = None

    @property
    def measure(self) -> Measure:
        if self.calendar:
            return calendar_duration
        return partial(working_duration, hours=self.working_hours)

    @property
    def phase_names(self) -> tuple[str, ...]:
        return (*PRESET_PHASES, *(phase.name for phase in self.extra_phases))


@dataclass(frozen=True)
class PrMetrics:
    record: PullRequestRecord
    lines: int
    size: str
    phases: dict[str, PhaseValue | None]
    hours: dict[str, float | None]
    first_reviewer: str | None
    review_rounds: int | None
    reviews: tuple[Review, ...]
    areas: tuple[str, ...] = ()
    ticket: str | None = None

    @property
    def last_activity(self) -> datetime:
        return max(event.at for event in self.record.events)


def select_records(
    records: Iterable[PullRequestRecord],
    scope: Scope,
    team_logins: Collection[str],
    excluded_logins: Collection[str],
) -> list[PullRequestRecord]:
    members = scope.members | {login.lower() for login in team_logins}
    return [
        record
        for record in records
        if record.pr.repo in scope.repos
        and not is_bot(record.pr.author, record.pr.author_type, excluded_logins)
        and (not scope.has_team or record.pr.author.lower() in members)
    ]


def measure_pr(record: PullRequestRecord, options: Options) -> PrMetrics:
    events = record.events
    phases = dict(preset_phases(events))
    for phase in options.extra_phases:
        phases[phase.name] = adhoc_phase(events, phase.from_event, phase.to_event)
    if record.pr.stacked and not options.include_stacked:
        phases.update(dict.fromkeys(STACK_SENSITIVE))
    measure = options.measure
    reviews = tuple(counted_reviews(record.pr.author, record.reviews))
    lines = size_lines(record.files, options.size.ignore_globs)
    merged_at = record.pr.merged_at
    pattern = options.ticket_pattern
    return PrMetrics(
        record=record,
        lines=lines,
        size=size_bucket(lines, options.size.thresholds),
        phases=phases,
        hours={name: None if value is None else value.duration(measure) / _HOUR for name, value in phases.items()},
        first_reviewer=reviews[0].author if reviews else None,
        review_rounds=review_rounds(reviews, record.commits, merged_at) if merged_at else None,
        reviews=reviews,
        areas=areas_touched(record.files, options.areas, options.size.ignore_globs),
        ticket=ticket_key(pattern, record.pr.title, record.pr.head_ref) if pattern else None,
    )


def duration_samples(
    metrics: Sequence[PrMetrics],
    names: Sequence[str],
    since: datetime,
    options: Options,
    until: datetime | None = None,
    split_areas: bool = False,
) -> list[Sample]:
    """One sample per pull request and metric that ended in [since, until).

    With split_areas, a pull request that touches several areas gives one sample per area, and one in no area
    gives a sample for NO_AREA.
    """
    zone = options.working_hours.timezone
    samples = []
    for item in metrics:
        pr = item.record.pr
        for rank, name in enumerate(names):
            if name == REVIEW_ROUNDS:
                value, end = item.review_rounds, pr.merged_at
            else:
                phase = item.phases.get(name)
                value, end = item.hours.get(name), phase.end if phase else None
            if value is None or end is None or end < since or (until is not None and end >= until):
                continue
            areas = (item.areas or (NO_AREA,)) if split_areas else ("",)
            samples.extend(
                Sample(
                    metric=name,
                    metric_rank=rank,
                    value=float(value),
                    end_local=end.astimezone(zone).replace(tzinfo=None),
                    repo=pr.repo,
                    author=pr.author,
                    size=item.size,
                    size_rank=SIZE_BUCKETS.index(item.size),
                    reviewer=item.first_reviewer,
                    area=area,
                    ticket=item.ticket or NO_TICKET,
                )
                for area in areas
            )
    return samples
