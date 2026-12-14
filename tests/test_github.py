import json
import subprocess
from datetime import datetime, timezone

import httpx
import pytest
from fake_github import FakeGitHub, load_repo_fixture

from ghstat.github import (
    GitHubAuthError,
    GitHubError,
    GraphQLClient,
    default_branch,
    gh_token,
    fetch_details,
    list_pull_requests,
    team_members,
)

UTC = timezone.utc


def pr_node(number: int, updated: str) -> dict:
    empty = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": []}
    return {
        "id": f"PR_{number}",
        "number": number,
        "state": "MERGED",
        "createdAt": updated,
        "updatedAt": updated,
        "mergedAt": updated,
        "closedAt": updated,
        "commits": dict(empty),
        "reviews": dict(empty),
        "files": dict(empty),
        "timelineItems": dict(empty),
    }


class Recorder:
    def __init__(self, responses: list[httpx.Response]) -> None:
        self.responses = responses
        self.sleeps: list[float] = []
        self.waits: list[str] = []
        self.calls = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        return self.responses.pop(0)

    def client(self, clock: float = 1_000.0, max_attempts: int = 6) -> GraphQLClient:
        return GraphQLClient(
            "token",
            transport=httpx.MockTransport(self.handle),
            sleep=self.sleeps.append,
            clock=lambda: clock,
            max_attempts=max_attempts,
            on_wait=lambda reason, seconds: self.waits.append(f"{reason}: {seconds:g}s"),
        )


OK = httpx.Response(200, json={"data": {"ok": True}})


def test_pagination_stops_at_the_first_pull_request_older_than_the_cutoff() -> None:
    nodes = [pr_node(number, f"2026-12-0{number}T12:00:00Z") for number in range(1, 6)]
    github = FakeGitHub({"o/r": {"default_branch": "main", "pull_requests": nodes, "follow_ups": {}}}, page_size=2)
    client = GraphQLClient("token", transport=github.transport())

    pages = list(list_pull_requests(client, "o/r", datetime(2026, 12, 2, 18, tzinfo=UTC)))

    assert [[listing.number for listing in page] for page in pages] == [[5, 4], [3]]
    assert github.pull_request_pages_requested("o/r") == 2


def test_pagination_reads_every_page_when_nothing_is_older_than_the_cutoff() -> None:
    nodes = [pr_node(number, f"2026-12-0{number}T12:00:00Z") for number in range(1, 6)]
    github = FakeGitHub({"o/r": {"default_branch": "main", "pull_requests": nodes, "follow_ups": {}}}, page_size=2)
    client = GraphQLClient("token", transport=github.transport())

    pages = list(list_pull_requests(client, "o/r", datetime(2026, 1, 1, tzinfo=UTC)))

    assert [listing.number for page in pages for listing in page] == [5, 4, 3, 2, 1]
    assert github.pull_request_pages_requested("o/r") == 3


def test_nested_connections_are_followed_until_complete() -> None:
    github = FakeGitHub({"acme/api": load_repo_fixture("acme_api")}, page_size=20)
    client = GraphQLClient("token", transport=github.transport())

    pages = list_pull_requests(client, "acme/api", datetime(2026, 1, 1, tzinfo=UTC))
    ids = [listing.id for page in pages for listing in page]
    nodes = {node["number"]: node for node in fetch_details(client, ids)}

    assert [node["commit"]["oid"] for node in nodes[1]["commits"]["nodes"]] == ["a1", "a2"]
    assert nodes[1]["commits"]["pageInfo"]["hasNextPage"] is False
    assert [item["__typename"] for item in nodes[2]["timelineItems"]["nodes"]] == [
        "ReadyForReviewEvent",
        "ConvertToDraftEvent",
        "ReadyForReviewEvent",
        "MergedEvent",
    ]
    follow_ups = [request["variables"] for request in github.requests if "node(id:" in request["query"]]
    assert follow_ups == [
        {"id": "PR_api_2", "cursor": "api2-timeline-1"},
        {"id": "PR_api_1", "cursor": "api1-commits-1"},
    ]
    assert 20 not in nodes


def test_default_branch_and_team_members() -> None:
    github = FakeGitHub({"acme/web": load_repo_fixture("acme_web")}, teams={"acme/core": ["alice", "bob"]})
    client = GraphQLClient("token", transport=github.transport())
    assert default_branch(client, "acme/web") == "trunk"
    assert team_members(client, "acme/core") == ["alice", "bob"]
    with pytest.raises(GitHubError, match="read:org"):
        team_members(client, "acme/missing")


def test_server_errors_are_retried_with_backoff() -> None:
    recorder = Recorder([httpx.Response(502), httpx.Response(503), OK])
    assert recorder.client().query("{ ok }", {}) == {"ok": True}
    assert recorder.sleeps == [2.0, 4.0]
    assert recorder.waits == [
        "GitHub returned HTTP 502, attempt 1 of 6: 2s",
        "GitHub returned HTTP 503, attempt 2 of 6: 4s",
    ]


def test_secondary_rate_limit_waits_for_retry_after() -> None:
    limited = httpx.Response(
        403, headers={"retry-after": "30"}, json={"message": "You have exceeded a secondary rate limit."}
    )
    recorder = Recorder([limited, OK])
    assert recorder.client().query("{ ok }", {}) == {"ok": True}
    assert recorder.sleeps == [30.0]


def test_secondary_rate_limit_without_retry_after_waits_a_minute() -> None:
    limited = httpx.Response(403, json={"message": "You have exceeded a secondary rate limit."})
    recorder = Recorder([limited, OK])
    assert recorder.client().query("{ ok }", {}) == {"ok": True}
    assert recorder.sleeps == [60.0]


def test_exhausted_primary_rate_limit_waits_until_reset_before_the_next_request() -> None:
    last_allowed = httpx.Response(
        200, json={"data": {"ok": 1}}, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1100"}
    )
    recorder = Recorder([last_allowed, OK])
    client = recorder.client(clock=1_000.0)
    assert client.query("{ ok }", {}) == {"ok": 1}
    assert recorder.sleeps == []
    assert client.query("{ ok }", {}) == {"ok": True}
    assert recorder.sleeps == [101.0]
    assert recorder.waits == ["GitHub rate limit exhausted: 101s"]


def test_graphql_rate_limited_error_waits_until_reset_and_retries() -> None:
    limited = httpx.Response(
        200,
        json={"errors": [{"type": "RATE_LIMITED", "message": "API rate limit exceeded"}]},
        headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1050"},
    )
    recorder = Recorder([limited, OK])
    assert recorder.client(clock=1_000.0).query("{ ok }", {}) == {"ok": True}
    assert recorder.sleeps == [51.0]


def test_gives_up_after_the_last_attempt() -> None:
    recorder = Recorder([httpx.Response(502) for _ in range(3)])
    with pytest.raises(GitHubError, match="gave up after 3 attempts"):
        recorder.client(max_attempts=3).query("{ ok }", {})
    assert recorder.calls == 3


def test_graphql_errors_are_not_retried() -> None:
    missing = httpx.Response(
        200, json={"data": {"repository": None}, "errors": [{"type": "NOT_FOUND", "message": "Could not resolve"}]}
    )
    recorder = Recorder([missing])
    with pytest.raises(GitHubError, match="Could not resolve"):
        recorder.client().query("{ ok }", {})
    assert recorder.sleeps == []


def test_rejected_token_is_an_auth_error() -> None:
    recorder = Recorder([httpx.Response(401, json={"message": "Bad credentials"})])
    with pytest.raises(GitHubAuthError, match="gh auth login"):
        recorder.client().query("{ ok }", {})


def test_requests_carry_the_token_and_the_variables() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return OK

    GraphQLClient("secret", transport=httpx.MockTransport(handle)).query("query { x }", {"a": 1})
    assert seen[0].headers["authorization"] == "Bearer secret"
    assert json.loads(seen[0].content) == {"query": "query { x }", "variables": {"a": 1}}


def test_gh_token_reads_the_gh_login() -> None:
    def run(*_: object, **__: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(["gh"], 0, stdout="gho_abc\n", stderr="")

    assert gh_token(run) == "gho_abc"


def test_gh_token_without_gh_tells_the_user_to_log_in() -> None:
    def missing(*_: object, **__: object) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("gh")

    def logged_out(*_: object, **__: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(["gh"], 1, stdout="", stderr="not logged in")

    for run in (missing, logged_out):
        with pytest.raises(GitHubAuthError, match="gh auth login"):
            gh_token(run)
