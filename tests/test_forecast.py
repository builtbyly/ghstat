from datetime import date, datetime

import pytest

from ghstat.forecast import (
    ForecastError,
    at_confidence_high,
    at_confidence_low,
    done_within,
    weekly_history,
    weeks_to_finish,
)


def test_weekly_history_keeps_only_full_weeks_and_counts_empty_ones() -> None:
    merged = [datetime(2026, 11, 3, 10), datetime(2026, 11, 12, 9), datetime(2026, 11, 13, 9), datetime(2026, 11, 25)]
    # Wednesday 2026-11-04 to Wednesday 2026-11-25: the first full week starts Monday 9 November, and the week of
    # 23 November ends after the period.
    weeks = weekly_history(merged, date(2026, 11, 4), date(2026, 11, 25))
    assert weeks == {date(2026, 11, 9): 2, date(2026, 11, 16): 0}


def test_a_steady_rate_finishes_in_the_same_week_in_every_run() -> None:
    assert set(weeks_to_finish([5], 46, runs=100)) == {10}
    assert set(done_within([5], 8, runs=100)) == {40}


def test_a_varying_rate_spreads_the_outcomes() -> None:
    needed = weeks_to_finish([1, 9], 20, runs=2000)
    assert min(needed) < at_confidence_high(needed, 50) < at_confidence_high(needed, 95) <= max(needed)


def test_confidence_reads_the_safe_end_of_the_runs() -> None:
    values = list(range(1, 101))
    assert at_confidence_high(values, 85) == 85
    assert at_confidence_low(values, 85) == 16
    assert at_confidence_low(values, 50) == 51


@pytest.mark.parametrize(("history", "message"), [([], "no full week"), ([0, 0], "nothing merged")])
def test_a_history_without_merges_cannot_forecast(history: list[int], message: str) -> None:
    with pytest.raises(ForecastError, match=message):
        weeks_to_finish(history, 3)
