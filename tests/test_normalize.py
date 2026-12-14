from datetime import datetime, timezone

from fake_github import load_repo_fixture

from ghstat.events import EventType
from ghstat.normalize import normalize

UTC = timezone.utc
E = EventType


def raw_pr(repo_fixture: str, number: int) -> dict:
    fixture = load_repo_fixture(repo_fixture)
    node = next(node for node in fixture["pull_requests"] if node["number"] == number)
    for key, page in fixture["follow_ups"].get(node["id"], {}).items():
        node[key]["nodes"].extend(page["nodes"])
    return node


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def kinds(record) -> list[tuple[EventType, datetime, str | None]]:
    return [(event.type, event.at, event.actor) for event in record.events]


def test_never_draft_pull_request_is_ready_when_opened() -> None:
    record = normalize(raw_pr("acme_api", 1), "acme/api", "main")
    assert kinds(record) == [
        (E.FIRST_COMMIT, utc("2026-11-30T09:00"), "alice"),
        (E.OPENED, utc("2026-11-30T13:00"), "alice"),
        (E.READY_FOR_REVIEW, utc("2026-11-30T13:00"), "alice"),
        (E.REVIEW_REQUESTED, utc("2026-11-30T13:00"), "bob"),
        (E.FIRST_REVIEW, utc("2026-12-01T10:00"), "bob"),
        (E.CHANGES_REQUESTED, utc("2026-12-01T10:00"), "bob"),
        (E.APPROVED, utc("2026-12-02T09:00"), "bob"),
        (E.MERGED, utc("2026-12-02T11:00"), "alice"),
    ]
    assert record.pr.stacked is False
    assert (record.pr.author, record.pr.state, record.pr.merged_at) == ("alice", "MERGED", utc("2026-12-02T11:00"))
    assert [commit.oid for commit in record.commits] == ["a1", "a2"]
    assert len(record.reviews) == 3


def test_draft_round_trip_events() -> None:
    record = normalize(raw_pr("acme_api", 2), "acme/api", "main")
    assert [(event.type, event.at) for event in record.events] == [
        (E.FIRST_COMMIT, utc("2026-12-07T08:00")),
        (E.OPENED, utc("2026-12-07T09:00")),
        (E.READY_FOR_REVIEW, utc("2026-12-07T12:00")),
        (E.CONVERTED_TO_DRAFT, utc("2026-12-07T14:00")),
        (E.READY_FOR_REVIEW, utc("2026-12-08T09:00")),
        (E.FIRST_REVIEW, utc("2026-12-08T13:00")),
        (E.APPROVED, utc("2026-12-08T13:00")),
        (E.MERGED, utc("2026-12-08T15:00")),
    ]


def test_pull_request_retargeted_from_a_feature_branch_is_stacked() -> None:
    assert normalize(raw_pr("acme_api", 3), "acme/api", "main").pr.stacked is True


def test_pull_request_based_on_another_branch_is_stacked() -> None:
    assert normalize(raw_pr("acme_web", 11), "acme/web", "trunk").pr.stacked is True
    assert normalize(raw_pr("acme_web", 10), "acme/web", "trunk").pr.stacked is False


def test_bot_reviews_do_not_count_as_first_review() -> None:
    record = normalize(raw_pr("acme_web", 10), "acme/web", "trunk")
    first_review = [event for event in record.events if event.type is E.FIRST_REVIEW]
    assert [(event.at, event.actor) for event in first_review] == [(utc("2026-12-14T14:00"), "bob")]
    requested = [event.actor for event in record.events if event.type is E.REVIEW_REQUESTED]
    assert requested == ["core"]


def test_closed_without_merge() -> None:
    record = normalize(raw_pr("acme_api", 8), "acme/api", "main")
    assert record.events[-1].type is E.CLOSED
    assert E.MERGED not in {event.type for event in record.events}


def test_open_draft_has_no_ready_event() -> None:
    record = normalize(raw_pr("acme_web", 13), "acme/web", "trunk")
    assert [event.type for event in record.events] == [E.FIRST_COMMIT, E.OPENED]


def test_ready_pull_request_converted_to_draft_later_was_ready_at_open() -> None:
    node = raw_pr("acme_api", 7)
    node["timelineItems"]["nodes"] = [
        {"__typename": "ConvertToDraftEvent", "createdAt": "2026-12-17T10:00:00Z", "actor": {"login": "alice"}},
    ]
    node["isDraft"] = True
    record = normalize(node, "acme/api", "main")
    assert [event.type for event in record.events] == [
        E.FIRST_COMMIT,
        E.OPENED,
        E.READY_FOR_REVIEW,
        E.CONVERTED_TO_DRAFT,
    ]


def test_deleted_author_becomes_ghost() -> None:
    node = raw_pr("acme_api", 7)
    node["author"] = None
    assert normalize(node, "acme/api", "main").pr.author == "ghost"


def test_branch_name_is_kept() -> None:
    assert normalize(raw_pr("acme_api", 3), "acme/api", "main").pr.head_ref == "carol/ABC-1-wire-handlers"
