import re

import pytest

from ghstat.stats import distribution
from ghstat.tickets import ticket_key, ticket_order

KEY = re.compile("[A-Z][A-Z0-9]+-[0-9]+")


@pytest.mark.parametrize(
    ("title", "branch", "expected"),
    [
        ("ABC-1 Add rate limiter", "alice/rate-limiter", "ABC-1"),
        ("Fix the flaky test (ABC-12)", None, "ABC-12"),
        ("Add rate limiter", "alice/rate-limiter", None),
        ("ABC-2 Refactor storage, as ABC-1 needs", "bob/storage", "ABC-2"),
        ("Wire limiter into handlers", "carol/ABC-1-wire-handlers", "ABC-1"),
        ("ABC-3 Add metrics", "alice/ABC-4-metrics", "ABC-3"),
        ("Add metrics", None, None),
    ],
    ids=["title", "end of title", "no key", "two keys", "branch only", "title before branch", "no branch stored"],
)
def test_ticket_key_is_the_first_match_in_the_title_then_the_branch(
    title: str, branch: str | None, expected: str | None
) -> None:
    assert ticket_key(KEY, title, branch) == expected


def test_a_lowercase_key_in_a_branch_is_the_same_ticket() -> None:
    anycase = re.compile("(?i)[A-Z][A-Z0-9]+-[0-9]+")
    assert ticket_key(anycase, "Add metrics", "alice/abc-3-metrics") == "ABC-3"
    assert ticket_key(KEY, "Add metrics", "alice/abc-3-metrics") is None


def test_tickets_sort_by_project_then_number() -> None:
    keys = ["ABC-10", "XY-1", "ABC-2", "ABC-1"]
    assert sorted(keys, key=ticket_order) == ["ABC-1", "ABC-2", "ABC-10", "XY-1"]


def test_distribution_gives_n_mean_and_percentiles() -> None:
    assert distribution([1, 3], [50, 85]) == {"n": 2, "mean": 2.0, "p50": 2.0, "p85": 2.7}


def test_distribution_of_nothing_has_no_mean_or_percentiles() -> None:
    assert distribution([], [50, 85]) == {"n": 0, "mean": None, "p50": None, "p85": None}
