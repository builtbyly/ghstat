from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from ghstat.config import WorkingHours
from ghstat.workhours import calendar_duration, working_duration

AMS = ZoneInfo("Europe/Amsterdam")
UTC = timezone.utc

OFFICE = WorkingHours(
    timezone=AMS,
    days=frozenset(range(5)),
    start=time(9),
    end=time(18),
    holidays=frozenset({date(2026, 12, 25), date(2026, 12, 26)}),
)

NIGHT_SHIFT_EVERY_DAY = WorkingHours(
    timezone=AMS,
    days=frozenset(range(7)),
    start=time(0),
    end=time(6),
    holidays=frozenset(),
)


def local(*args: int) -> datetime:
    return datetime(*args, tzinfo=AMS).astimezone(UTC)


def hours(value: float) -> timedelta:
    return timedelta(hours=value)


def test_design_example_friday_evening_to_monday_morning_is_one_hour() -> None:
    assert working_duration(local(2026, 12, 11, 17), local(2026, 12, 14, 9), OFFICE) == hours(1)
    assert calendar_duration(local(2026, 12, 11, 17), local(2026, 12, 14, 9)) == hours(64)


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        pytest.param(local(2026, 12, 8, 10), local(2026, 12, 8, 12, 30), 2.5, id="same-day inside hours"),
        pytest.param(local(2026, 12, 8, 7), local(2026, 12, 8, 20), 9, id="same-day spanning the whole window"),
        pytest.param(local(2026, 12, 8, 19), local(2026, 12, 8, 23), 0, id="same-day after hours"),
        pytest.param(local(2026, 12, 8, 17), local(2026, 12, 9, 10), 2, id="overnight"),
        pytest.param(local(2026, 12, 12, 10), local(2026, 12, 13, 15), 0, id="weekend only"),
        pytest.param(local(2026, 12, 7, 9), local(2026, 12, 14, 9), 45, id="one full week"),
        pytest.param(local(2026, 12, 24, 17), local(2026, 12, 28, 10), 2, id="holiday and weekend skipped"),
        pytest.param(local(2026, 12, 25, 10), local(2026, 12, 25, 16), 0, id="inside a holiday"),
    ],
)
def test_working_duration(start: datetime, end: datetime, expected: float) -> None:
    assert working_duration(start, end, OFFICE) == hours(expected)


def test_zero_and_reversed_intervals_are_zero() -> None:
    moment = local(2026, 12, 8, 10)
    assert working_duration(moment, moment, OFFICE) == timedelta(0)
    assert working_duration(moment, moment - hours(3), OFFICE) == timedelta(0)
    assert calendar_duration(moment, moment - hours(3)) == timedelta(0)


def test_dst_change_over_a_weekend_uses_each_days_own_offset() -> None:
    friday = local(2026, 3, 27, 17)
    monday = local(2026, 3, 30, 10)
    assert calendar_duration(friday, monday) == hours(64)
    assert working_duration(friday, monday, OFFICE) == hours(2)


def test_spring_forward_inside_the_window_shortens_the_day() -> None:
    start = local(2026, 3, 29, 0)
    end = local(2026, 3, 29, 6)
    assert working_duration(start, end, NIGHT_SHIFT_EVERY_DAY) == hours(5)


def test_fall_back_inside_the_window_lengthens_the_day() -> None:
    start = local(2026, 10, 25, 0)
    end = local(2026, 10, 25, 6)
    assert working_duration(start, end, NIGHT_SHIFT_EVERY_DAY) == hours(7)


def test_input_in_other_offsets_is_compared_as_absolute_time() -> None:
    start = datetime(2026, 12, 8, 13, tzinfo=timezone(timedelta(hours=5)))
    end = datetime(2026, 12, 8, 10, tzinfo=UTC)
    assert working_duration(start, end, OFFICE) == hours(2)
