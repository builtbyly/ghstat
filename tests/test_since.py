from datetime import date

import pytest

from ghstat.since import SinceError, parse_since

TODAY = date(2026, 12, 13)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-01-01", date(2026, 1, 1)),
        ("90d", date(2026, 9, 14)),
        ("0d", TODAY),
        ("6w", date(2026, 11, 1)),
        ("3m", date(2026, 9, 13)),
        ("6m", date(2026, 6, 13)),
        ("12m", date(2025, 12, 13)),
        ("1y", date(2025, 12, 13)),
        (" 6W ", date(2026, 11, 1)),
    ],
)
def test_parse_since(value: str, expected: date) -> None:
    assert parse_since(value, TODAY) == expected


def test_months_clamp_to_the_end_of_a_shorter_month() -> None:
    assert parse_since("3m", date(2026, 5, 31)) == date(2026, 2, 28)
    assert parse_since("6m", date(2026, 8, 31)) == date(2026, 2, 28)
    assert parse_since("12m", date(2028, 2, 29)) == date(2027, 2, 28)


@pytest.mark.parametrize("value", ["yesterday", "5m", "2026-13-01", "-3d", "3", ""])
def test_invalid_values_are_rejected(value: str) -> None:
    with pytest.raises(SinceError):
        parse_since(value, TODAY)
