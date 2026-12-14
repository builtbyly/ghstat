from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ghstat.events import Event, EventType

GHOST = "ghost"
SUBMITTED_STATES = frozenset({"COMMENTED", "APPROVED", "CHANGES_REQUESTED", "DISMISSED"})


@dataclass(frozen=True)
class PullRequest:
    repo: str
    number: int
    title: str
    url: str
    author: str
    author_type: str
    base_ref: str
    stacked: bool
    state: str
    is_draft: bool
    created_at: datetime
    updated_at: datetime
    merged_at: datetime | None
    closed_at: datetime | None
    head_ref: str | None = None  # the branch; None for a pull request synced before ghstat stored it


@dataclass(frozen=True)
class Review:
    author: str
    author_is_bot: bool
    state: str
    submitted_at: datetime | None


@dataclass(frozen=True)
class ChangedFile:
    path: str
    additions: int
    deletions: int


@dataclass(frozen=True)
class Commit:
    oid: str
    authored_at: datetime
    committed_at: datetime


@dataclass(frozen=True)
class PullRequestRecord:
    pr: PullRequest
    events: tuple[Event, ...]
    reviews: tuple[Review, ...]
    files: tuple[ChangedFile, ...]
    commits: tuple[Commit, ...]


def parse_timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def counted_reviews(author: str, reviews: tuple[Review, ...]) -> list[Review]:
    counted = [
        review
        for review in reviews
        if review.submitted_at is not None
        and review.state in SUBMITTED_STATES
        and not review.author_is_bot
        and review.author.lower() != author.lower()
    ]
    return sorted(counted, key=lambda review: review.submitted_at)


def normalize(raw: dict[str, Any], repo: str, default_branch: str) -> PullRequestRecord:
    author_node = raw.get("author") or {}
    timeline = sorted((item for item in raw["timelineItems"]["nodes"] if item), key=lambda item: item["createdAt"])
    pr = PullRequest(
        repo=repo,
        number=raw["number"],
        title=raw["title"],
        url=raw["url"],
        author=author_node.get("login") or GHOST,
        author_type=author_node.get("__typename") or "User",
        base_ref=raw["baseRefName"],
        stacked=_is_stacked(raw["baseRefName"], timeline, default_branch),
        state=raw["state"],
        is_draft=raw["isDraft"],
        created_at=parse_timestamp(raw["createdAt"]),
        updated_at=parse_timestamp(raw["updatedAt"]),
        merged_at=_optional_timestamp(raw.get("mergedAt")),
        closed_at=_optional_timestamp(raw.get("closedAt")),
        head_ref=raw.get("headRefName"),
    )
    reviews = tuple(_review(node) for node in raw["reviews"]["nodes"] if node)
    commits = tuple(_commit(node["commit"]) for node in raw["commits"]["nodes"] if node)
    files = tuple(
        ChangedFile(node["path"], node["additions"], node["deletions"]) for node in raw["files"]["nodes"] if node
    )
    events = _events(pr, timeline, counted_reviews(pr.author, reviews), commits)
    return PullRequestRecord(pr=pr, events=events, reviews=reviews, files=files, commits=commits)


def _events(
    pr: PullRequest, timeline: list[dict[str, Any]], reviews: list[Review], commits: tuple[Commit, ...]
) -> tuple[Event, ...]:
    events = [Event(EventType.OPENED, pr.created_at, pr.author)]
    if commits:
        events.append(Event(EventType.FIRST_COMMIT, min(commit.authored_at for commit in commits), pr.author))
    draft_items = [item for item in timeline if item["__typename"] in ("ReadyForReviewEvent", "ConvertToDraftEvent")]
    opened_as_draft = draft_items[0]["__typename"] == "ReadyForReviewEvent" if draft_items else pr.is_draft
    if not opened_as_draft:
        events.append(Event(EventType.READY_FOR_REVIEW, pr.created_at, pr.author))
    for item in timeline:
        kind = item["__typename"]
        at = parse_timestamp(item["createdAt"])
        if kind == "ReadyForReviewEvent":
            events.append(Event(EventType.READY_FOR_REVIEW, at, _login(item.get("actor"))))
        elif kind == "ConvertToDraftEvent":
            events.append(Event(EventType.CONVERTED_TO_DRAFT, at, _login(item.get("actor"))))
        elif kind == "ReviewRequestedEvent":
            events.append(Event(EventType.REVIEW_REQUESTED, at, _reviewer_name(item.get("requestedReviewer"))))
    if reviews:
        events.append(Event(EventType.FIRST_REVIEW, reviews[0].submitted_at, reviews[0].author))
    for review in reviews:
        if review.state == "CHANGES_REQUESTED":
            events.append(Event(EventType.CHANGES_REQUESTED, review.submitted_at, review.author))
        elif review.state == "APPROVED":
            events.append(Event(EventType.APPROVED, review.submitted_at, review.author))
    if pr.merged_at is not None:
        events.append(Event(EventType.MERGED, pr.merged_at, _merger(timeline)))
    elif pr.state == "CLOSED" and pr.closed_at is not None:
        events.append(Event(EventType.CLOSED, pr.closed_at, None))
    return tuple(sorted(events, key=lambda event: event.at))


def _is_stacked(base_ref: str, timeline: list[dict[str, Any]], default_branch: str) -> bool:
    bases = {base_ref}
    for item in timeline:
        if item["__typename"] == "BaseRefChangedEvent":
            bases.update(ref for ref in (item.get("previousRefName"), item.get("currentRefName")) if ref)
    return any(base != default_branch for base in bases)


def _review(node: dict[str, Any]) -> Review:
    author = node.get("author") or {}
    return Review(
        author=author.get("login") or GHOST,
        author_is_bot=author.get("__typename") == "Bot",
        state=node["state"],
        submitted_at=_optional_timestamp(node.get("submittedAt")),
    )


def _commit(node: dict[str, Any]) -> Commit:
    return Commit(
        oid=node["oid"],
        authored_at=parse_timestamp(node["authoredDate"]),
        committed_at=parse_timestamp(node["committedDate"]),
    )


def _merger(timeline: list[dict[str, Any]]) -> str | None:
    merged = [item for item in timeline if item["__typename"] == "MergedEvent"]
    return _login(merged[-1].get("actor")) if merged else None


def _reviewer_name(node: dict[str, Any] | None) -> str | None:
    if not node:
        return None
    return node.get("login") or node.get("slug")


def _login(node: dict[str, Any] | None) -> str | None:
    return node.get("login") if node else None


def _optional_timestamp(value: str | None) -> datetime | None:
    return parse_timestamp(value) if value else None
