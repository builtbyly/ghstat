from __future__ import annotations

import re
from datetime import date, timedelta

PRESET_MONTHS = {"3m": 3, "6m": 6, "12m": 12, "1y": 12}
_RELATIVE = re.compile(r"(\d+)([dw])")


class SinceError(ValueError):
    pass


def parse_since(value: str, today: date) -> date:
    text = value.strip().lower()
    if text in PRESET_MONTHS:
        return _months_before(today, PRESET_MONTHS[text])
    relative = _RELATIVE.fullmatch(text)
    if relative:
        count, unit = int(relative.group(1)), relative.group(2)
        return today - timedelta(days=count if unit == "d" else 7 * count)
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise SinceError(
            f"invalid --since {value!r}: use a date (2026-01-01), days or weeks (90d, 6w), or 3m, 6m, 12m, 1y"
        ) from None


def _months_before(today: date, months: int) -> date:
    index = today.year * 12 + today.month - 1 - months
    year, month = divmod(index, 12)
    month += 1
    next_month = date(year + month // 12, month % 12 + 1, 1)
    last_day = (next_month - timedelta(days=1)).day
    return date(year, month, min(today.day, last_day))
