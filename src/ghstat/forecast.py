"""Monte Carlo forecasts over weekly throughput.

Each run builds a possible future by drawing, week after week, the merge count of a random week from the history.
Over many runs, the spread of outcomes says how likely each result is. Weeks are drawn independently, so the
forecast assumes the future looks like the history: the same people, the same kind of work.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from datetime import date, datetime, timedelta

RUNS = 10_000
SEED = 2026
MAX_WEEKS = 520


class ForecastError(ValueError):
    """The history cannot support a forecast."""


def weekly_history(merged_local: Sequence[datetime], first_day: date, end_day: date) -> dict[date, int]:
    """Merges per full week (Monday to Sunday) inside [first_day, end_day), zero weeks included.

    A week that starts before first_day or ends after end_day is partial and is left out, because a partial week
    would read as a slow week.
    """
    first_monday = first_day + timedelta(days=-first_day.weekday() % 7)
    weeks = {}
    monday = first_monday
    while monday + timedelta(days=7) <= end_day:
        weeks[monday] = 0
        monday += timedelta(days=7)
    for moment in merged_local:
        week = moment.date() - timedelta(days=moment.weekday())
        if week in weeks:
            weeks[week] += 1
    return weeks


def weeks_to_finish(history: Sequence[int], count: int, runs: int = RUNS, seed: int = SEED) -> list[int]:
    """For each run, the number of weeks until `count` items are done; sorted, shortest first."""
    _check(history)
    rng = random.Random(seed)
    results = []
    for _ in range(runs):
        done = weeks = 0
        while done < count and weeks < MAX_WEEKS:
            done += rng.choice(history)
            weeks += 1
        results.append(weeks)
    return sorted(results)


def done_within(history: Sequence[int], weeks: int, runs: int = RUNS, seed: int = SEED) -> list[int]:
    """For each run, the number of items done in `weeks` weeks; sorted, fewest first."""
    _check(history)
    rng = random.Random(seed)
    return sorted(sum(rng.choice(history) for _ in range(weeks)) for _ in range(runs))


def at_confidence_high(sorted_values: Sequence[int], confidence: int) -> int:
    """The value that `confidence`% of runs stay at or below: for weeks needed."""
    index = math.ceil(confidence / 100 * len(sorted_values)) - 1
    return sorted_values[max(index, 0)]


def at_confidence_low(sorted_values: Sequence[int], confidence: int) -> int:
    """The value that `confidence`% of runs reach or exceed: for items done."""
    index = math.floor((100 - confidence) / 100 * len(sorted_values))
    return sorted_values[min(index, len(sorted_values) - 1)]


def _check(history: Sequence[int]) -> None:
    if not history:
        raise ForecastError("no full week of history in the period; widen it with --since")
    if not any(history):
        raise ForecastError("nothing merged in the history period, so there is no rate to forecast from")
