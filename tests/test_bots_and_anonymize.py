import pytest

from ghstat.anonymize import Anonymizer
from ghstat.bots import is_bot


@pytest.mark.parametrize(
    ("login", "account_type", "expected"),
    [
        ("dependabot", "Bot", True),
        ("some-app", "Bot", True),
        ("dependabot[bot]", "User", True),
        ("Renovate", "User", True),
        ("github-actions", "User", True),
        ("deploy-pipeline", "User", True),
        ("alice", "User", False),
    ],
)
def test_is_bot(login: str, account_type: str, expected: bool) -> None:
    assert is_bot(login, account_type, {"deploy-pipeline"}) is expected


def test_aliases_are_stable_distinct_and_numbered_per_role() -> None:
    first = Anonymizer({"author": ["alice", "bob", "carol"], "reviewer": ["bob", "dave"]})
    again = Anonymizer({"author": ["carol", "Alice", "bob", "bob"], "reviewer": ["dave", "bob"]})
    authors = [first.alias("author", login) for login in ("alice", "bob", "carol")]
    assert sorted(authors) == ["author-1", "author-2", "author-3"]
    assert authors == [again.alias("author", login) for login in ("alice", "bob", "carol")]
    assert sorted(first.alias("reviewer", login) for login in ("bob", "dave")) == ["reviewer-1", "reviewer-2"]
    assert first.alias("reviewer", None) is None
