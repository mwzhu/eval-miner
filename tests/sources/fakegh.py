"""An in-memory GitHub for the source tests. It speaks the same `fetch(endpoint, fields)` contract
as `gh_fetch`, keeps every call, and wraps flat lists into paged connections like the real API."""

from __future__ import annotations

import re
from typing import Any

from evalminer.sources.github import GhError

_PR_CONNECTIONS = {
    "commits": "commits(first",
    "reviews": "reviews(first",
    "threads": "reviewThreads(first",
    "conversation": "conversation: comments(first",
}


def oid(n: int) -> str:
    return f"{n:040x}"


def author(login: str | None, typename: str = "User") -> dict[str, str] | None:
    return None if login is None else {"login": login, "__typename": typename}


def commit(n: int, headline: str = "work", at: str = "2026-11-01T10:00:00Z", parents: int = 1) -> dict[str, Any]:
    return {
        "commit": {
            "oid": oid(n),
            "committedDate": at,
            "messageHeadline": headline,
            "parents": {"totalCount": parents},
        }
    }


def comment(
    db_id: int,
    body: str,
    by: dict[str, str] | None,
    at: str = "2026-11-02T10:00:00Z",
    original: int | None = None,
    edited: str | None = None,
) -> dict[str, Any]:
    return {
        "databaseId": db_id,
        "url": f"https://example.test/c/{db_id}",
        "body": body,
        "createdAt": at,
        "lastEditedAt": edited,
        "diffHunk": f"@@ hunk {db_id} @@\n+line",
        "author": by,
        "originalCommit": None if original is None else {"oid": oid(original)},
    }


def thread(
    thread_id: str,
    *comments: dict[str, Any],
    path: str = "infra/main.tf",
    line: int | None = 12,
    original_line: int | None = None,
    resolved: bool = False,
    outdated: bool = False,
) -> dict[str, Any]:
    return {
        "id": thread_id,
        "isResolved": resolved,
        "isOutdated": outdated,
        "path": path,
        "line": line,
        "originalLine": original_line,
        "comments": list(comments),
    }


def review(
    db_id: int,
    state: str,
    by: dict[str, str] | None,
    at: str = "2026-11-03T09:00:00Z",
    on: int | None = None,
    body: str = "",
    edited: str | None = None,
) -> dict[str, Any]:
    return {
        "databaseId": db_id,
        "state": state,
        "submittedAt": at,
        "lastEditedAt": edited,
        "body": body,
        "url": f"https://example.test/r/{db_id}",
        "author": by,
        "commit": None if on is None else {"oid": oid(on)},
    }


def conversation(db_id: int, body: str, by: dict[str, str] | None, at: str = "2026-11-02T08:00:00Z") -> dict[str, Any]:
    return {
        "databaseId": db_id,
        "url": f"https://example.test/cc/{db_id}",
        "body": body,
        "createdAt": at,
        "lastEditedAt": None,
        "author": by,
    }


def pull(
    number: int = 7,
    *,
    commits: list[dict[str, Any]],
    threads: list[dict[str, Any]] | None = None,
    reviews: list[dict[str, Any]] | None = None,
    conversation: list[dict[str, Any]] | None = None,
    by: dict[str, str] | None = None,
    created: str = "2026-11-01T09:00:00Z",
    merged: str | None = "2026-11-03T12:00:00Z",
    closed: str | None = "2026-11-03T12:00:00Z",
) -> dict[str, Any]:
    return {
        "number": number,
        "title": f"Add vault {number}",
        "url": f"https://example.test/pull/{number}",
        "createdAt": created,
        "closedAt": closed,
        "mergedAt": merged,
        "baseRefName": "main",
        "baseRefOid": oid(900),
        "additions": 12,
        "deletions": 3,
        "changedFiles": 2,
        "author": by if by is not None else author("dana"),
        "commits": commits,
        "reviews": reviews or [],
        "threads": threads or [],
        "conversation": conversation or [],
    }


def file(name: str, patch: str | None = "@@ -1 +1 @@\n-a\n+b") -> dict[str, str]:
    item = {"filename": name}
    if patch is not None:
        item["patch"] = patch
    return item


class FakeGithub:
    def __init__(
        self,
        repo: str = "acme/infra",
        *,
        pulls: list[dict[str, Any]] | None = None,
        commit_files: dict[int, list[dict[str, str]]] | None = None,
        compares: dict[tuple[int, int], tuple[int, list[dict[str, str]]]] | None = None,
        searches: dict[str, list[dict[str, Any]]] | None = None,
        pull_files: dict[int, list[dict[str, str]]] | None = None,
        failures: dict[str, GhError] | None = None,
        page_size: int = 100,
        issue_count: int | None = None,
    ) -> None:
        self.repo = repo
        self.pulls = {pr["number"]: pr for pr in pulls or []}
        self.commit_files = commit_files or {}
        self.compares = compares or {}
        self.searches = searches or {}
        self.pull_files = pull_files or {}
        self.failures = failures or {}
        self.page_size = page_size
        self.issue_count = issue_count
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, endpoint: str, fields: Any) -> Any:
        fields = dict(fields)
        self.calls.append((endpoint, fields))
        for needle, error in self.failures.items():
            if needle in endpoint:
                raise error
        if endpoint == "graphql":
            return {"data": self._graphql(fields)}
        return self._rest(endpoint, fields)

    def rest_calls(self, needle: str) -> list[dict[str, Any]]:
        return [fields for endpoint, fields in self.calls if needle in endpoint]

    def graphql_calls(self) -> list[dict[str, Any]]:
        return [fields for endpoint, fields in self.calls if endpoint == "graphql"]

    def _connection(self, nodes: list[Any], after: str | None) -> dict[str, Any]:
        start = int(after or 0)
        stop = start + self.page_size
        return {
            "pageInfo": {"hasNextPage": stop < len(nodes), "endCursor": str(stop)},
            "nodes": nodes[start:stop],
        }

    def _graphql(self, fields: dict[str, Any]) -> dict[str, Any]:
        query: str = fields["query"]
        if "search(" in query:
            return {"search": self._search(fields)}
        if "node(id" in query:
            for pr in self.pulls.values():
                for item in pr["threads"]:
                    if item["id"] == fields["id"]:
                        return {"node": {"comments": self._connection(item["comments"], fields.get("after"))}}
            raise GhError("no such thread")
        pr = self.pulls.get(fields["number"])
        if pr is None:
            return {"repository": {"pullRequest": None}}
        out = {key: value for key, value in pr.items() if key not in _PR_CONNECTIONS}
        for key, marker in _PR_CONNECTIONS.items():
            if marker not in query:
                continue
            nodes = pr[key]
            if key == "threads":
                nodes = [{**item, "comments": self._connection(item["comments"], None)} for item in nodes]
            out[key] = self._connection(nodes, fields.get("after"))
        return {"repository": {"pullRequest": out}}

    def _search(self, fields: dict[str, Any]) -> dict[str, Any]:
        text: str = fields["q"]
        nodes = next(found for needle, found in self.searches.items() if needle in text)
        if "files(first" not in fields["query"]:
            nodes = [{key: value for key, value in node.items() if key != "files"} for node in nodes]
        page = self._connection(nodes, fields.get("after"))
        return {"issueCount": self.issue_count or len(nodes), **page}

    def _rest(self, endpoint: str, fields: dict[str, Any]) -> Any:
        per_page, page = fields.get("per_page", 30), fields.get("page", 1)

        def window(items: list[Any]) -> list[Any]:
            return items[(page - 1) * per_page : page * per_page]

        if match := re.fullmatch(rf"repos/{self.repo}/commits/([0-9a-f]{{40}})", endpoint):
            return {"sha": match[1], "files": window(self.commit_files[int(match[1], 16)])}
        if match := re.fullmatch(rf"repos/{self.repo}/compare/([0-9a-f]{{40}})\.\.\.([0-9a-f]{{40}})", endpoint):
            known = self.compares.get((int(match[1], 16), int(match[2], 16)))
            if known is None:
                raise GhError("Not Found (HTTP 404)", 404)
            merge_base, files = known
            return {"merge_base_commit": {"sha": oid(merge_base)}, "files": files[:300] if page == 1 else []}
        if match := re.fullmatch(rf"repos/{self.repo}/pulls/(\d+)/files", endpoint):
            return window(self.pull_files[int(match[1])])
        raise GhError(f"unexpected endpoint {endpoint}", 500)
