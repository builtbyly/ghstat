import copy
import json
import re
from pathlib import Path
from typing import Any

import httpx

FIXTURES = Path(__file__).parent / "fixtures"
_NESTED_KEY = re.compile(r"PullRequest \{ (\w+)\(")


def load_repo_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{name}.json").read_text())


class FakeGitHub:
    def __init__(
        self,
        repos: dict[str, dict[str, Any]],
        teams: dict[str, list[str]] | None = None,
        page_size: int = 3,
    ) -> None:
        self.repos = repos
        self.teams = teams or {}
        self.page_size = page_size
        self.requests: list[dict[str, Any]] = []
        self.detail_ids: list[str] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        query, variables = body["query"], body["variables"]
        self.requests.append(body)
        if "defaultBranchRef" in query:
            repo = self.repos[f"{variables['owner']}/{variables['name']}"]
            return _data({"repository": {"defaultBranchRef": {"name": repo["default_branch"]}}})
        if "pullRequests(" in query:
            return _data({"repository": {"pullRequests": self._page(variables)}})
        if "nodes(ids:" in query:
            by_id = {node["id"]: node for repo in self.repos.values() for node in repo["pull_requests"]}
            self.detail_ids.extend(variables["ids"])
            return _data({"nodes": [copy.deepcopy(by_id.get(node_id)) for node_id in variables["ids"]]})
        if "node(id:" in query:
            key = _NESTED_KEY.search(query).group(1)
            follow_up = self._follow_up(variables["id"])[key]
            return _data({"node": {key: copy.deepcopy(follow_up)}})
        if "organization(" in query:
            team = f"{variables['org']}/{variables['slug']}"
            if team not in self.teams:
                return _data({"organization": {"team": None}})
            nodes = [{"login": login} for login in self.teams[team]]
            return _data(
                {
                    "organization": {
                        "team": {"members": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}
                    }
                }
            )
        raise AssertionError(f"unexpected query: {query}")

    def pull_request_pages_requested(self, repo: str) -> int:
        owner, name = repo.split("/")
        return sum(
            1
            for request in self.requests
            if "pullRequests(" in request["query"]
            and request["variables"]["owner"] == owner
            and request["variables"]["name"] == name
        )

    def _page(self, variables: dict[str, Any]) -> dict[str, Any]:
        repo = self.repos[f"{variables['owner']}/{variables['name']}"]
        ordered = sorted(repo["pull_requests"], key=lambda node: node["updatedAt"], reverse=True)
        start = int(variables["cursor"] or 0)
        end = start + self.page_size
        return {
            "pageInfo": {"hasNextPage": end < len(ordered), "endCursor": str(end)},
            "nodes": copy.deepcopy(ordered[start:end]),
        }

    def _follow_up(self, node_id: str) -> dict[str, Any]:
        for repo in self.repos.values():
            if node_id in repo["follow_ups"]:
                return repo["follow_ups"][node_id]
        raise AssertionError(f"no follow-up for {node_id}")


def _data(data: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json={"data": data}, headers={"x-ratelimit-remaining": "4999"})
