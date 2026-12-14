from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ghstat.config import WorkingHours

_ZERO = timedelta(0)


def calendar_duration(start: datetime, end: datetime) -> timedelta:
    return max(end - start, _ZERO)


def working_duration(start: datetime, end: datetime, hours: WorkingHours) -> timedelta:
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    if end <= start:
        return _ZERO
    zone = hours.timezone
    day = start.astimezone(zone).date()
    last_day = end.astimezone(zone).date()
    total = _ZERO
    while day <= last_day:
        if day.weekday() in hours.days and day not in hours.holidays:
            window_start = datetime.combine(day, hours.start, tzinfo=zone).astimezone(timezone.utc)
            window_end = datetime.combine(day, hours.end, tzinfo=zone).astimezone(timezone.utc)
            overlap = min(window_end, end) - max(window_start, start)
            if overlap > _ZERO:
                total += overlap
        day += timedelta(days=1)
    return total
