from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from ghstat.config import WorkingHours
from ghstat.events import Event, EventType
from ghstat.normalize import Commit, Review
from ghstat.phases import adhoc_phase, preset_phases, review_rounds
from ghstat.workhours import calendar_duration, working_duration

UTC = timezone.utc
E = EventType


def at(hour: int, minute: int = 0, day: int = 8) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)


def timeline(*pairs: tuple[EventType, datetime]) -> list[Event]:
    return sorted((Event(kind, moment) for kind, moment in pairs), key=lambda event: event.at)


def hours_of(phases: dict, name: str) -> float | None:
    value = phases[name]
    if value is None:
        return None
    return value.duration(calendar_duration) / timedelta(hours=1)


def all_hours(events: list[Event]) -> dict[str, float | None]:
    phases = preset_phases(events)
    return {name: hours_of(phases, name) for name in ("coding", "pickup", "review", "merge", "total")}


def test_never_draft_pull_request() -> None:
    events = timeline(
        (E.FIRST_COMMIT, at(8)),
        (E.OPENED, at(9)),
        (E.READY_FOR_REVIEW, at(9)),
        (E.REVIEW_REQUESTED, at(9, 5)),
        (E.FIRST_REVIEW, at(11)),
        (E.CHANGES_REQUESTED, at(11)),
        (E.APPROVED, at(14)),
        (E.MERGED, at(15, 30)),
    )
    assert all_hours(events) == {"coding": 1, "pickup": 2, "review": 3, "merge": 1.5, "total": 7.5}
    phases = preset_phases(events)
    assert [phases[name].end for name in ("coding", "pickup", "review", "merge", "total")] == [
        at(9),
        at(11),
        at(14),
        at(15, 30),
        at(15, 30),
    ]


def test_opened_as_draft_counts_the_draft_time_as_coding() -> None:
    events = timeline(
        (E.FIRST_COMMIT, at(8)),
        (E.OPENED, at(9)),
        (E.READY_FOR_REVIEW, at(13)),
        (E.FIRST_REVIEW, at(14)),
        (E.APPROVED, at(15)),
        (E.MERGED, at(16)),
    )
    assert all_hours(events) == {"coding": 5, "pickup": 1, "review": 1, "merge": 1, "total": 8}


def test_draft_round_trip_moves_time_from_pickup_and_review_to_coding() -> None:
    events = timeline(
        (E.FIRST_COMMIT, at(8)),
        (E.OPENED, at(9)),
        (E.READY_FOR_REVIEW, at(9)),
        (E.CONVERTED_TO_DRAFT, at(10)),
        (E.READY_FOR_REVIEW, at(12)),
        (E.FIRST_REVIEW, at(13)),
        (E.CONVERTED_TO_DRAFT, at(14)),
        (E.READY_FOR_REVIEW, at(14, 30)),
        (E.APPROVED, at(16)),
        (E.MERGED, at(17)),
    )
    result = all_hours(events)
    assert result == {"coding": 3.5, "pickup": 2, "review": 2.5, "merge": 1, "total": 9}
    assert sum(result[name] for name in ("coding", "pickup", "review", "merge")) == result["total"]
    assert preset_phases(events)["coding"].intervals == (
        (at(8), at(9)),
        (at(10), at(12)),
        (at(14), at(14, 30)),
    )


def test_draft_without_a_later_ready_runs_to_the_end_of_the_phase() -> None:
    events = timeline(
        (E.FIRST_COMMIT, at(8)),
        (E.OPENED, at(9)),
        (E.READY_FOR_REVIEW, at(9)),
        (E.CONVERTED_TO_DRAFT, at(9, 30)),
        (E.FIRST_REVIEW, at(10)),
        (E.CLOSED, at(12)),
    )
    assert all_hours(events) == {"coding": 1.5, "pickup": 0.5, "review": None, "merge": None, "total": None}


def test_missing_events_leave_phases_undefined() -> None:
    unreviewed = timeline((E.FIRST_COMMIT, at(8)), (E.OPENED, at(9)), (E.READY_FOR_REVIEW, at(9)))
    assert all_hours(unreviewed) == {"coding": 1, "pickup": None, "review": None, "merge": None, "total": None}

    never_ready = timeline((E.FIRST_COMMIT, at(8)), (E.OPENED, at(9)))
    assert all_hours(never_ready) == {"coding": None, "pickup": None, "review": None, "merge": None, "total": None}

    merged_without_approval = timeline(
        (E.FIRST_COMMIT, at(8)),
        (E.OPENED, at(9)),
        (E.READY_FOR_REVIEW, at(9)),
        (E.FIRST_REVIEW, at(10)),
        (E.MERGED, at(12)),
    )
    assert all_hours(merged_without_approval) == {
        "coding": 1,
        "pickup": 1,
        "review": None,
        "merge": None,
        "total": 4,
    }


def test_review_ends_at_the_last_approval_before_the_merge() -> None:
    events = timeline(
        (E.FIRST_COMMIT, at(8)),
        (E.OPENED, at(9)),
        (E.READY_FOR_REVIEW, at(9)),
        (E.FIRST_REVIEW, at(10)),
        (E.APPROVED, at(12)),
        (E.APPROVED, at(14)),
        (E.MERGED, at(16)),
        (E.APPROVED, at(17)),
    )
    result = all_hours(events)
    assert (result["review"], result["merge"]) == (4, 2)


def test_review_before_ready_gives_zero_pickup() -> None:
    events = timeline(
        (E.FIRST_COMMIT, at(8)),
        (E.OPENED, at(9)),
        (E.FIRST_REVIEW, at(10)),
        (E.READY_FOR_REVIEW, at(11)),
        (E.APPROVED, at(12)),
        (E.MERGED, at(13)),
    )
    assert all_hours(events)["pickup"] == 0


def test_phase_duration_uses_the_given_measure() -> None:
    amsterdam = ZoneInfo("Europe/Amsterdam")
    office = WorkingHours(amsterdam, frozenset(range(5)), time(9), time(18), frozenset({date(2026, 12, 25)}))

    def local(day: int, hour: int) -> datetime:
        return datetime(2026, 12, day, hour, tzinfo=amsterdam).astimezone(UTC)

    events = timeline(
        (E.FIRST_COMMIT, local(11, 10)),
        (E.OPENED, local(11, 17)),
        (E.READY_FOR_REVIEW, local(11, 17)),
        (E.FIRST_REVIEW, local(14, 9)),
    )
    pickup = preset_phases(events)["pickup"]
    assert pickup.duration(lambda start, end: working_duration(start, end, office)) == timedelta(hours=1)
    assert pickup.duration(calendar_duration) == timedelta(hours=64)


def test_adhoc_phase_runs_from_first_from_event_to_next_to_event() -> None:
    events = timeline(
        (E.FIRST_COMMIT, at(8)),
        (E.OPENED, at(9)),
        (E.READY_FOR_REVIEW, at(9)),
        (E.CONVERTED_TO_DRAFT, at(10)),
        (E.REVIEW_REQUESTED, at(10, 30)),
        (E.READY_FOR_REVIEW, at(12)),
        (E.APPROVED, at(13)),
        (E.APPROVED, at(15)),
        (E.MERGED, at(16)),
    )

    def adhoc_hours(start: EventType, end: EventType) -> float | None:
        value = adhoc_phase(events, start, end)
        return None if value is None else value.duration(calendar_duration) / timedelta(hours=1)

    assert adhoc_hours(E.OPENED, E.MERGED) == 7
    assert adhoc_hours(E.REVIEW_REQUESTED, E.APPROVED) == 2.5
    assert adhoc_hours(E.CONVERTED_TO_DRAFT, E.READY_FOR_REVIEW) == 2
    assert adhoc_hours(E.FIRST_REVIEW, E.MERGED) is None
    assert adhoc_hours(E.MERGED, E.APPROVED) is None
    assert adhoc_phase(events, E.OPENED, E.MERGED).end == at(16)


def review(hour: int, state: str = "COMMENTED") -> Review:
    return Review(author="reviewer", author_is_bot=False, state=state, submitted_at=at(hour))


def commit(hour: int) -> Commit:
    return Commit(oid=f"c{hour}", authored_at=at(hour), committed_at=at(hour))


def test_review_rounds_count_each_review_that_sends_work_back_once() -> None:
    assert review_rounds([], [commit(8)], at(18)) == 0
    assert review_rounds([review(10, "APPROVED")], [commit(8)], at(11)) == 0
    assert (
        review_rounds([review(10, "CHANGES_REQUESTED"), review(13, "APPROVED")], [commit(8), commit(11)], at(14)) == 1
    )
    assert review_rounds([review(10)], [commit(8), commit(11), commit(12)], at(14)) == 1
    assert review_rounds([review(10), review(11)], [commit(12)], at(14)) == 1
    assert review_rounds([review(10)], [commit(12)], at(11)) == 0
    assert review_rounds([review(10)], [commit(12)], None) == 1
    assert review_rounds([review(10, "CHANGES_REQUESTED"), review(12, "APPROVED")], [], at(13)) == 1
    assert (
        review_rounds(
            [review(10, "CHANGES_REQUESTED"), review(12, "CHANGES_REQUESTED"), review(14, "APPROVED")],
            [commit(11), commit(13)],
            at(15),
        )
        == 2
    )
