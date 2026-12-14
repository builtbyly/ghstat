from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from ghstat.events import Event, EventType
from ghstat.normalize import Commit, Review

Span = tuple[datetime, datetime]
Measure = Callable[[datetime, datetime], timedelta]


@dataclass(frozen=True)
class PhaseValue:
    intervals: tuple[Span, ...]
    end: datetime

    def duration(self, measure: Measure) -> timedelta:
        return sum((measure(start, end) for start, end in self.intervals), timedelta(0))


def preset_phases(events: Sequence[Event]) -> dict[str, PhaseValue | None]:
    first_commit = _first(events, EventType.FIRST_COMMIT)
    ready = _first(events, EventType.READY_FOR_REVIEW)
    first_review = _first(events, EventType.FIRST_REVIEW)
    merged = _first(events, EventType.MERGED)
    approvals = [event.at for event in events if event.type is EventType.APPROVED and merged and event.at <= merged]
    last_approved = max(approvals) if approvals else None
    drafts = _draft_spans(events)

    pickup_span = _span(ready, first_review)
    review_span = _span(first_review, last_approved)
    returned_to_author = _intersect(drafts, _union(pickup_span or (), review_span or ()))
    coding_span = _span(first_commit, ready)
    return {
        "coding": _value(_union(coding_span, returned_to_author) if coding_span is not None else None, ready),
        "pickup": _value(_subtract(pickup_span, drafts) if pickup_span is not None else None, first_review),
        "review": _value(_subtract(review_span, drafts) if review_span is not None else None, last_approved),
        "merge": _value(_span(last_approved, merged), merged),
        "total": _value(_span(first_commit, merged), merged),
    }


def adhoc_phase(events: Sequence[Event], from_event: EventType, to_event: EventType) -> PhaseValue | None:
    start = _first(events, from_event)
    if start is None:
        return None
    end = next((event.at for event in events if event.type is to_event and event.at >= start), None)
    return _value(_span(start, end), end)


def review_rounds(reviews: Sequence[Review], commits: Sequence[Commit], merged_at: datetime | None) -> int:
    submitted = sorted(
        ((review.submitted_at, review.state) for review in reviews if review.submitted_at is not None),
        key=lambda pair: pair[0],
    )
    boundaries = [*(at for at, _ in submitted[1:]), merged_at]
    return sum(
        state == "CHANGES_REQUESTED"
        or any(start < commit.committed_at and (end is None or commit.committed_at < end) for commit in commits)
        for (start, state), end in zip(submitted, boundaries)
    )


def _first(events: Sequence[Event], kind: EventType) -> datetime | None:
    return min((event.at for event in events if event.type is kind), default=None)


def _draft_spans(events: Sequence[Event]) -> tuple[Span, ...]:
    spans: list[Span] = []
    ordered = sorted(events, key=lambda event: event.at)
    for index, event in enumerate(ordered):
        if event.type is not EventType.CONVERTED_TO_DRAFT:
            continue
        back = next((later.at for later in ordered[index + 1 :] if later.type is EventType.READY_FOR_REVIEW), None)
        spans.append((event.at, back or datetime.max.replace(tzinfo=event.at.tzinfo)))
    return _union(tuple(spans))


def _span(start: datetime | None, end: datetime | None) -> tuple[Span, ...] | None:
    if start is None or end is None:
        return None
    return ((start, end),) if end > start else ()


def _value(intervals: tuple[Span, ...] | None, end: datetime | None) -> PhaseValue | None:
    if intervals is None or end is None:
        return None
    return PhaseValue(intervals, end)


def _union(*sets: tuple[Span, ...]) -> tuple[Span, ...]:
    merged: list[Span] = []
    for start, end in sorted(span for spans in sets for span in spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return tuple(merged)


def _intersect(left: tuple[Span, ...], right: tuple[Span, ...]) -> tuple[Span, ...]:
    pieces = (
        (max(a_start, b_start), min(a_end, b_end))
        for a_start, a_end in left
        for b_start, b_end in right
        if max(a_start, b_start) < min(a_end, b_end)
    )
    return _union(tuple(pieces))


def _subtract(spans: tuple[Span, ...], cuts: tuple[Span, ...]) -> tuple[Span, ...]:
    result: list[Span] = []
    for start, end in spans:
        cursor = start
        for cut_start, cut_end in cuts:
            if cut_end <= cursor or cut_start >= end:
                continue
            if cut_start > cursor:
                result.append((cursor, cut_start))
            cursor = max(cursor, cut_end)
        if cursor < end:
            result.append((cursor, end))
    return tuple(result)
