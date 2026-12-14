from __future__ import annotations

import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from ghstat.normalize import parse_timestamp

ENDPOINT = "https://api.github.com/graphql"
LIST_PAGE_SIZE = 100
DETAILS_BATCH_SIZE = 20
NESTED_PAGE_SIZE = 100
RETRYABLE_STATUS = frozenset({500, 502, 503, 504})


class GitHubError(Exception):
    pass


class GitHubAuthError(GitHubError):
    pass


def gh_token(run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> str:
    try:
        result = run(["gh", "auth", "token"], capture_output=True, text=True, check=False)
    except FileNotFoundError:
        raise GitHubAuthError("the GitHub CLI (gh) is not installed: install it, then run `gh auth login`") from None
    token = result.stdout.strip()
    if result.returncode != 0 or not token:
        raise GitHubAuthError("gh is not logged in: run `gh auth login`")
    return token


class GraphQLClient:
    def __init__(
        self,
        token: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
        max_attempts: int = 6,
        on_wait: Callable[[str, float], None] = lambda reason, seconds: None,
    ) -> None:
        self._http = httpx.Client(
            transport=transport,
            headers={"Authorization": f"Bearer {token}", "User-Agent": "ghstat"},
            timeout=60,
        )
        self._sleep = sleep
        self._clock = clock
        self._max_attempts = max_attempts
        self._on_wait = on_wait
        self._exhausted_until: float | None = None

    def close(self) -> None:
        self._http.close()

    def query(self, text: str, variables: dict[str, Any]) -> dict[str, Any]:
        for attempt in range(1, self._max_attempts + 1):
            self._wait_for_rate_limit_reset()
            try:
                response = self._http.post(ENDPOINT, json={"query": text, "variables": variables})
            except httpx.TransportError as error:
                self._retry_or_raise(attempt, _backoff(attempt), f"network error: {error}")
                continue
            self._remember_rate_limit(response)
            delay = self._retry_delay(response, attempt)
            if delay is not None:
                self._retry_or_raise(attempt, delay, f"GitHub returned HTTP {response.status_code}")
                continue
            if response.status_code == 401:
                raise GitHubAuthError("GitHub rejected the gh token: run `gh auth login` again")
            if response.status_code >= 400:
                raise GitHubError(f"GitHub returned HTTP {response.status_code}: {response.text[:300]}")
            payload = response.json()
            errors = payload.get("errors") or []
            if any(error.get("type") == "RATE_LIMITED" for error in errors):
                self._retry_or_raise(attempt, self._primary_limit_delay(), "GitHub rate limit")
                continue
            if errors:
                raise GitHubError("; ".join(error.get("message", str(error)) for error in errors))
            return payload["data"]
        raise AssertionError("unreachable")

    def _retry_or_raise(self, attempt: int, delay: float, reason: str) -> None:
        if attempt == self._max_attempts:
            raise GitHubError(f"{reason}; gave up after {attempt} attempts")
        if delay > 0:
            self._on_wait(f"{reason}, attempt {attempt} of {self._max_attempts}", delay)
            self._sleep(delay)

    def _retry_delay(self, response: httpx.Response, attempt: int) -> float | None:
        if response.status_code in RETRYABLE_STATUS:
            return _backoff(attempt)
        if response.status_code not in (403, 429):
            return None
        if response.headers.get("x-ratelimit-remaining") == "0":
            return self._primary_limit_delay()
        if "retry-after" in response.headers:
            return float(response.headers["retry-after"])
        if "secondary rate limit" in response.text.lower():
            return 60.0 * attempt
        return None

    def _remember_rate_limit(self, response: httpx.Response) -> None:
        if response.headers.get("x-ratelimit-remaining") == "0" and "x-ratelimit-reset" in response.headers:
            self._exhausted_until = float(response.headers["x-ratelimit-reset"])

    def _wait_for_rate_limit_reset(self) -> None:
        if self._exhausted_until is None:
            return
        remaining = self._exhausted_until - self._clock()
        self._exhausted_until = None
        if remaining > 0:
            self._on_wait("GitHub rate limit exhausted", remaining + 1)
            self._sleep(remaining + 1)

    def _primary_limit_delay(self) -> float:
        return 0.0 if self._exhausted_until is not None else 60.0


def _backoff(attempt: int) -> float:
    return float(min(2**attempt, 60))


_PR_FIELDS = """
  id number title url state isDraft createdAt updatedAt mergedAt closedAt baseRefName headRefName
  author { __typename login }
"""

_NESTED = {
    "commits": ("commits", "commit { oid authoredDate committedDate }"),
    "reviews": ("reviews", "author { __typename login } state submittedAt"),
    "files": ("files", "path additions deletions"),
    "timelineItems": (
        "timelineItems",
        """
        __typename
        ... on ReadyForReviewEvent { createdAt actor { login } }
        ... on ConvertToDraftEvent { createdAt actor { login } }
        ... on ReviewRequestedEvent {
          createdAt actor { login }
          requestedReviewer { __typename ... on User { login } ... on Team { slug } }
        }
        ... on MergedEvent { createdAt actor { login } }
        ... on ClosedEvent { createdAt actor { login } }
        ... on BaseRefChangedEvent { createdAt previousRefName currentRefName }
        """,
    ),
}
_TIMELINE_TYPES = (
    "itemTypes: [READY_FOR_REVIEW_EVENT, CONVERT_TO_DRAFT_EVENT, REVIEW_REQUESTED_EVENT, "
    "MERGED_EVENT, CLOSED_EVENT, BASE_REF_CHANGED_EVENT]"
)


def _connection(key: str, after: str = "") -> str:
    field, selection = _NESTED[key]
    arguments = f"first: {NESTED_PAGE_SIZE}{after}"
    if key == "timelineItems":
        arguments += f", {_TIMELINE_TYPES}"
    return f"{field}({arguments}) {{ pageInfo {{ hasNextPage endCursor }} nodes {{ {selection} }} }}"


LIST_QUERY = (
    "query($owner: String!, $name: String!, $cursor: String) {\n"
    "  repository(owner: $owner, name: $name) {\n"
    f"    pullRequests(first: {LIST_PAGE_SIZE}, after: $cursor, orderBy: {{field: UPDATED_AT, direction: DESC}}) {{\n"
    "      pageInfo { hasNextPage endCursor }\n"
    "      nodes { id number state createdAt updatedAt mergedAt closedAt }\n"
    "    }\n  }\n}"
)

DETAILS_QUERY = (
    "query($ids: [ID!]!) {\n"
    f"  nodes(ids: $ids) {{ ... on PullRequest {{ {_PR_FIELDS} {' '.join(_connection(key) for key in _NESTED)} }} }}\n"
    "}"
)

DEFAULT_BRANCH_QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) { defaultBranchRef { name } }
}
"""

TEAM_MEMBERS_QUERY = """
query($org: String!, $slug: String!, $cursor: String) {
  organization(login: $org) {
    team(slug: $slug) {
      members(first: 100, after: $cursor) { pageInfo { hasNextPage endCursor } nodes { login } }
    }
  }
}
"""


def nested_query(key: str) -> str:
    return (
        "query($id: ID!, $cursor: String) {\n"
        f"  node(id: $id) {{ ... on PullRequest {{ {_connection(key, ', after: $cursor')} }} }}\n"
        "}"
    )


def default_branch(client: GraphQLClient, repo: str) -> str:
    owner, name = repo.split("/")
    data = client.query(DEFAULT_BRANCH_QUERY, {"owner": owner, "name": name})
    return (_repository(data, repo)["defaultBranchRef"] or {}).get("name", "")


@dataclass(frozen=True)
class Listing:
    id: str
    number: int
    open: bool
    created_at: datetime
    updated_at: datetime
    ended_at: datetime | None

    def active_since(self, cutoff: datetime) -> bool:
        return self.open or self.created_at >= cutoff or (self.ended_at is not None and self.ended_at >= cutoff)


def list_pull_requests(client: GraphQLClient, repo: str, cutoff: datetime) -> Iterator[list[Listing]]:
    owner, name = repo.split("/")
    cursor: str | None = None
    while True:
        data = client.query(LIST_QUERY, {"owner": owner, "name": name, "cursor": cursor})
        connection = _repository(data, repo)["pullRequests"]
        listings = [_listing(node) for node in connection["nodes"]]
        page = [listing for listing in listings if listing.updated_at >= cutoff]
        if page:
            yield page
        if len(page) < len(listings) or not connection["pageInfo"]["hasNextPage"]:
            return
        cursor = connection["pageInfo"]["endCursor"]


def fetch_details(client: GraphQLClient, ids: list[str]) -> list[dict[str, Any]]:
    data = client.query(DETAILS_QUERY, {"ids": ids})
    return [_complete(client, node) for node in data["nodes"] if node]


def _listing(node: dict[str, Any]) -> Listing:
    ended = node["mergedAt"] or node["closedAt"]
    return Listing(
        id=node["id"],
        number=node["number"],
        open=node["state"] == "OPEN",
        created_at=parse_timestamp(node["createdAt"]),
        updated_at=parse_timestamp(node["updatedAt"]),
        ended_at=parse_timestamp(ended) if ended else None,
    )


def team_members(client: GraphQLClient, team: str) -> list[str]:
    org, slug = team.split("/")
    logins: list[str] = []
    cursor: str | None = None
    while True:
        data = client.query(TEAM_MEMBERS_QUERY, {"org": org, "slug": slug, "cursor": cursor})
        found = (data.get("organization") or {}).get("team")
        if found is None:
            raise GitHubError(f"team {team} not found, or the gh token lacks the read:org scope")
        members = found["members"]
        logins.extend(node["login"] for node in members["nodes"])
        if not members["pageInfo"]["hasNextPage"]:
            return logins
        cursor = members["pageInfo"]["endCursor"]


def _complete(client: GraphQLClient, node: dict[str, Any]) -> dict[str, Any]:
    for key in _NESTED:
        connection = node[key]
        while connection["pageInfo"]["hasNextPage"]:
            data = client.query(nested_query(key), {"id": node["id"], "cursor": connection["pageInfo"]["endCursor"]})
            more = data["node"][key]
            connection["nodes"].extend(more["nodes"])
            connection["pageInfo"] = more["pageInfo"]
    return node


def _repository(data: dict[str, Any], repo: str) -> dict[str, Any]:
    repository = data.get("repository")
    if repository is None:
        raise GitHubError(f"repository {repo} not found or not visible to your gh login")
    return repository
