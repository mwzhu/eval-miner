"""GitHub pull requests as episodes. Every network call goes through one injectable `fetch`."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, Literal

from pydantic import AwareDatetime, Field, JsonValue, ValidationError, model_validator

from evalminer.sources import Unpinnable
from evalminer.spec import SpecError
from evalminer.timeline import Actor, Episode, Event, Frozen, State

Json = dict[str, Any]
Fetch = Callable[[str, Mapping[str, str | int]], Any]
"""`fetch("graphql", {"query": ..., **variables})` or `fetch("repos/o/n/...", {query params})`."""


class GhError(Exception):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


_STATUS = re.compile(r"HTTP (\d{3})")
_TRANSIENT = re.compile(r"HTTP 5\d\d|timed out|timeout|EOF|connection reset", re.IGNORECASE)


def gh_fetch(endpoint: str, fields: Mapping[str, str | int]) -> Any:
    # -f sends a raw string and -F coerces, so ids and logins that look like numbers or
    # start with "@" must go through -f.
    args = ["gh", "api", "--method", "POST" if endpoint == "graphql" else "GET", endpoint]
    for key, value in fields.items():
        args += ["-F" if isinstance(value, int) else "-f", f"{key}={value}"]
    for attempt in range(3):
        done = subprocess.run(args, capture_output=True, text=True, timeout=180)
        if done.returncode == 0:
            return json.loads(done.stdout)
        message = (done.stderr or done.stdout).strip()
        status = _STATUS.search(message)
        if attempt == 2 or not _TRANSIENT.search(message):
            raise GhError(message, int(status[1]) if status else None)
        time.sleep(2**attempt)
    raise AssertionError("unreachable")


class GithubOptions(Frozen):
    repo: str = Field(pattern=r"^[\w.-]+/[\w.-]+$")
    created_between: tuple[AwareDatetime, AwareDatetime]
    states: tuple[Literal["merged", "closed"], ...] = Field(default=("merged",), min_length=1)
    """Open pull requests are never returned: their history can still change."""
    paths: tuple[str, ...] = ()
    """Globs. Empty means every pull request."""
    limit: int | None = Field(default=None, ge=1)
    max_patch_chars: int = Field(default=6000, ge=1)

    @model_validator(mode="after")
    def _ordered(self) -> GithubOptions:
        if self.created_between[0] >= self.created_between[1]:
            raise ValueError("created_between must be [start, end] with start before end")
        return self


_ACTOR = "author { login __typename }"
_PAGE = "pageInfo { hasNextPage endCursor }"
_THREAD_COMMENT = f"databaseId url body createdAt lastEditedAt diffHunk {_ACTOR} originalCommit {{ oid }}"
_PR_FIELDS = (
    "number title url createdAt closedAt mergedAt baseRefName baseRefOid additions deletions changedFiles"
    f" {_ACTOR}"
)

# One cursor variable serves every connection: the first page selects all of them with a null
# cursor, and each follow-up page selects only the connection that still has more.
# GraphQL cost counts the requested `first` of every nested connection. Fifty commits with their
# parents keeps a whole pull request at cost 1; a hundred doubles it.
_CONNECTIONS = {
    "commits": (
        f"commits(first: 50, after: $after) {{ {_PAGE} nodes {{ commit {{"
        " oid committedDate messageHeadline parents(first: 2) { totalCount } } } }"
    ),
    "reviews": (
        f"reviews(first: 50, after: $after) {{ {_PAGE} nodes {{"
        f" databaseId state submittedAt lastEditedAt body url {_ACTOR} commit {{ oid }} }} }}"
    ),
    "threads": (
        f"threads: reviewThreads(first: 60, after: $after) {{ {_PAGE} nodes {{"
        " id isResolved isOutdated path line originalLine"
        f" comments(first: 20) {{ {_PAGE} nodes {{ {_THREAD_COMMENT} }} }} }} }}"
    ),
    "conversation": (
        f"conversation: comments(first: 100, after: $after) {{ {_PAGE} nodes {{"
        f" databaseId url body createdAt lastEditedAt {_ACTOR} }} }}"
    ),
}

_THREAD_COMMENTS = (
    "query($id: ID!, $after: String) { node(id: $id) { ... on PullRequestReviewThread {"
    f" comments(first: 100, after: $after) {{ {_PAGE} nodes {{ {_THREAD_COMMENT} }} }} }} }} }}"
)


def _pr_query(connections: Sequence[str]) -> str:
    selected = " ".join(_CONNECTIONS[name] for name in connections)
    return (
        "query($owner: String!, $name: String!, $number: Int!, $after: String) {"
        " repository(owner: $owner, name: $name) {"
        f" pullRequest(number: $number) {{ {_PR_FIELDS} {selected} }} }} }}"
    )


def _search_query(with_files: bool) -> str:
    files = "files(first: 100) { pageInfo { hasNextPage } nodes { path } }" if with_files else ""
    return (
        "query($q: String!, $after: String) {"
        f" search(query: $q, type: ISSUE, first: 100, after: $after) {{ issueCount {_PAGE}"
        f" nodes {{ ... on PullRequest {{ number createdAt {files} }} }} }} }}"
    )


_STATE_QUALIFIERS = {"merged": "is:merged", "closed": "is:closed is:unmerged"}
_SEARCH_CAP = 1000
_SHA = re.compile(r"[0-9a-f]{40}")
_UNCOMPARABLE = (404, 409, 422)
_FILES_PAGE = 100
_MAX_FILE_PAGES = 30
_COMPARE_FILE_CAP = 300


def _glob(pattern: str) -> re.Pattern[str]:
    """`*` and `?` stay inside one path segment, `**` crosses segments, a trailing `/` means the tree."""
    if pattern.endswith("/"):
        pattern += "**"
    out: list[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out))


def _utc(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _drain(connection: Json, more: Callable[[str], Json]) -> list[Json]:
    nodes = list(connection["nodes"])
    while connection["pageInfo"]["hasNextPage"]:
        connection = more(connection["pageInfo"]["endCursor"])
        nodes += connection["nodes"]
    return nodes


@contextmanager
def _comparable(base: str, head: str) -> Iterator[None]:
    try:
        yield
    except GhError as error:
        if error.status in _UNCOMPARABLE:
            raise Unpinnable(f"GitHub cannot compare {base[:12]}...{head[:12]}: {error}") from error
        raise


def _actor(author: Json | None) -> Actor:
    if author is None:
        return Actor(id="ghost", kind="system")
    return Actor(id=author["login"], kind="agent" if author["__typename"] == "Bot" else "person")


def _is_merge(commit: Json) -> bool:
    return commit["parents"]["totalCount"] > 1


def _has_early_thread(pr: Json) -> bool:
    closed_at = pr["mergedAt"] or pr["closedAt"]
    return any(
        thread["comments"] and (closed_at is None or _time(thread["comments"][0]["createdAt"]) < _time(closed_at))
        for thread in pr["threads"]
    )


def _state(index: int, commit: Json, patches: Mapping[str, Mapping[str, str]], limit: int) -> State:
    oid = commit["oid"].lower()
    merge = _is_merge(commit)
    # A merge from the base branch changes files the author never touched, so it carries no
    # changes: it must never look like a fix.
    changes = {} if merge else {name: patch[:limit] for name, patch in patches.get(oid, {}).items()}
    return State(
        id=oid,
        ordinal=index,
        at=_time(commit["committedDate"]),
        summary=commit["messageHeadline"],
        changes=changes,
        attrs={"merge": True} if merge else {},
    )


def _events(pr: Json, state_ids: set[str]) -> list[Event]:
    def known(commit: Json | None) -> str | None:
        oid = commit["oid"].lower() if commit else None
        return oid if oid in state_ids else None

    events: list[Event] = []
    for thread in pr["threads"]:
        comments = thread["comments"]
        if not comments:
            continue
        thread_id = f"t-{comments[0]['databaseId']}"
        line = thread["originalLine"] or thread["line"]
        for index, comment in enumerate(comments):
            opener = index == 0
            events.append(
                Event(
                    id=f"ic-{comment['databaseId']}",
                    at=_time(comment["createdAt"]),
                    edited_at=_time(comment["lastEditedAt"]) if comment["lastEditedAt"] else None,
                    actor=_actor(comment["author"]),
                    kind="inline_comment",
                    body=comment["body"],
                    subject=known(comment["originalCommit"]) if opener else None,
                    unit=thread["path"],
                    anchor=None if line is None else str(line),
                    thread=thread_id,
                    url=comment["url"],
                    attrs=(
                        {
                            "diff_hunk": comment["diffHunk"],
                            "resolved": thread["isResolved"],
                            "outdated": thread["isOutdated"],
                        }
                        if opener
                        else {}
                    ),
                )
            )
    for review in pr["reviews"]:
        if review["submittedAt"] is None:
            continue
        events.append(
            Event(
                id=f"rv-{review['databaseId']}",
                at=_time(review["submittedAt"]),
                edited_at=_time(review["lastEditedAt"]) if review["lastEditedAt"] else None,
                actor=_actor(review["author"]),
                kind="review",
                body=review["body"],
                subject=known(review["commit"]),
                url=review["url"],
                attrs={"state": review["state"]},
            )
        )
    for comment in pr["conversation"]:
        events.append(
            Event(
                id=f"cc-{comment['databaseId']}",
                at=_time(comment["createdAt"]),
                edited_at=_time(comment["lastEditedAt"]) if comment["lastEditedAt"] else None,
                actor=_actor(comment["author"]),
                kind="conversation_comment",
                body=comment["body"],
                url=comment["url"],
            )
        )
    events.sort(key=lambda event: event.at)
    return events


def _episode(repo: str, pr: Json, patches: Mapping[str, Mapping[str, str]], limit: int) -> Episode:
    states = tuple(_state(i, node["commit"], patches, limit) for i, node in enumerate(pr["commits"]))
    closed_at = pr["mergedAt"] or pr["closedAt"]
    return Episode(
        id=f"{repo.replace('/', '--')}--{pr['number']}",
        url=pr["url"],
        owner=_actor(pr["author"]),
        opened_at=_time(pr["createdAt"]),
        closed_at=_time(closed_at) if closed_at else None,
        terminal="merged" if pr["mergedAt"] else "closed" if pr["closedAt"] else None,
        states=states,
        events=tuple(_events(pr, {s.id for s in states})),
        attrs={
            "number": pr["number"],
            "repo": repo,
            "title": pr["title"],
            "base_branch": pr["baseRefName"],
            "base_oid": pr["baseRefOid"],
            "additions": pr["additions"],
            "deletions": pr["deletions"],
            "changed_files": pr["changedFiles"],
        },
    )


class GithubPulls:
    def __init__(self, options: dict[str, JsonValue], cache_dir: Path, fetch: Fetch = gh_fetch) -> None:
        try:
            self.options = GithubOptions.model_validate(options)
        except ValidationError as error:
            raise SpecError(f"github_pulls options: {error}") from error
        self._fetch = fetch
        self._repo = self.options.repo
        self._prefix = self._repo.replace("/", "--") + "--"
        self._dir = Path(cache_dir) / "github" / self._repo.replace("/", "--")
        self._globs = tuple(_glob(pattern) for pattern in self.options.paths)

    def discover(self) -> list[str]:
        start, end = (_utc(moment) for moment in self.options.created_between)
        key = json.dumps([start, end, sorted(set(self.options.states)), list(self.options.paths)])
        name = f"discover-{hashlib.sha256(key.encode()).hexdigest()[:16]}.json"
        numbers = self._cached(name, lambda: self._list(start, end))
        return [f"{self._prefix}{number}" for number in numbers[: self.options.limit]]

    def load(self, episode_id: str) -> Episode:
        number = self._number(episode_id)
        pr = self._pull(number)
        patches: dict[str, dict[str, str]] = {}
        # Commit patches cost one REST call per commit, and they only matter as the fixes a
        # review thread could be corrected by. A pull request with no thread opened before it
        # ended has nothing to correct, so its states carry no changes.
        if _has_early_thread(pr):
            for node in pr["commits"]:
                commit = node["commit"]
                if not _is_merge(commit):
                    oid = commit["oid"].lower()
                    patches[oid] = self._commit_patches(oid)
        return _episode(self._repo, pr, patches, self.options.max_patch_chars)

    def pin(self, episode: Episode, state: State) -> dict[str, str]:
        base_oid = str(episode.attrs["base_oid"])
        for sha in (base_oid, state.id):
            if not _SHA.fullmatch(sha):
                raise Unpinnable(f"{sha!r} is not a lowercase 40 hex commit sha")

        def merge_base() -> str:
            sha = self._fetch(f"repos/{self._repo}/compare/{base_oid}...{state.id}", {"per_page": 1})[
                "merge_base_commit"
            ]["sha"]
            if not _SHA.fullmatch(sha):
                raise Unpinnable(f"GitHub returned merge base {sha!r}, not a lowercase 40 hex sha")
            return sha

        with _comparable(base_oid, state.id):
            base_sha = self._cached(f"merge-base-{base_oid}-{state.id}.json", merge_base)
        return {"repo": self._repo, "head_sha": state.id, "base_sha": base_sha}

    def material(self, episode: Episode, state: State, units: Sequence[str]) -> dict[str, str]:
        base_sha = self.pin(episode, state)["base_sha"]
        limit = self.options.max_patch_chars * 4

        def compare() -> dict[str, str]:
            # `per_page` pages only the commit list, which we do not want. `files` is not paged:
            # GitHub returns the first 300 and nothing on page 2. A list that long may be cut
            # short, and a cut list would let the size gate pass a diff far over its limit.
            url = f"repos/{self._repo}/compare/{base_sha}...{state.id}"
            files = self._fetch(url, {"per_page": 1}).get("files", [])
            if len(files) >= _COMPARE_FILE_CAP:
                raise Unpinnable(
                    f"the diff has at least {_COMPARE_FILE_CAP} files and GitHub lists no more than that"
                )
            return {item["filename"]: item.get("patch", "")[:limit] for item in files}

        with _comparable(base_sha, state.id):
            files = self._cached(f"material-{base_sha}-{state.id}-{limit}.json", compare)
        wanted = set(units)
        return {name: patch for name, patch in files.items() if not wanted or name in wanted}

    def _number(self, episode_id: str) -> int:
        digits = episode_id.removeprefix(self._prefix)
        if digits == episode_id or not digits.isdigit():
            raise ValueError(f"{episode_id!r} is not an episode of {self._repo} (expected {self._prefix}<number>)")
        return int(digits)

    def _graphql(self, query: str, **variables: str | int | None) -> Json:
        body = self._fetch("graphql", {"query": query, **{k: v for k, v in variables.items() if v is not None}})
        if body.get("errors"):
            raise GhError(json.dumps(body["errors"]))
        return body["data"]

    def _cached(self, name: str, produce: Callable[[], Any]) -> Any:
        path = self._dir / name
        if path.exists():
            return json.loads(path.read_text())
        value = produce()
        self._write(path, value)
        return value

    def _write(self, path: Path, value: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        scratch = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        scratch.write_text(json.dumps(value))
        os.replace(scratch, path)

    def _files(self, endpoint: str) -> dict[str, str]:
        """filename -> patch for a commit, across pages. A file with no patch maps to ''."""
        files: dict[str, str] = {}
        for page in range(1, _MAX_FILE_PAGES + 1):
            batch = self._fetch(endpoint, {"per_page": _FILES_PAGE, "page": page}).get("files", [])
            fresh = {item["filename"]: item.get("patch", "") for item in batch}
            # Stops when a server ignores `page` and repeats the same files.
            repeated = fresh.keys() <= files.keys()
            files.update(fresh)
            if len(batch) < _FILES_PAGE or repeated:
                break
        return files

    def _commit_patches(self, oid: str) -> dict[str, str]:
        return self._cached(f"commit-{oid}.json", lambda: self._files(f"repos/{self._repo}/commits/{oid}"))

    def _pull(self, number: int) -> Json:
        path = self._dir / f"pr-{number}.json"
        if path.exists():
            return json.loads(path.read_text())
        pr = self._fetch_pull(number)
        # Only a finished pull request is cached: the core ignores everything after closed_at,
        # so a terminal payload never goes stale in a way that matters.
        if pr["mergedAt"] or pr["closedAt"]:
            self._write(path, pr)
        return pr

    def _fetch_pull(self, number: int) -> Json:
        owner, name = self._repo.split("/")

        def page(connections: Sequence[str], after: str | None = None) -> Json:
            data = self._graphql(_pr_query(connections), owner=owner, name=name, number=number, after=after)
            pr = data["repository"]["pullRequest"]
            if pr is None:
                raise LookupError(f"{self._repo} has no pull request #{number}")
            return pr

        def next_page(key: str, after: str) -> Json:
            return page((key,), after)[key]

        def next_thread_comments(thread_id: str, after: str) -> Json:
            return self._graphql(_THREAD_COMMENTS, id=thread_id, after=after)["node"]["comments"]

        pr = page(tuple(_CONNECTIONS))
        for key in _CONNECTIONS:
            pr[key] = _drain(pr[key], partial(next_page, key))
        for thread in pr["threads"]:
            thread["comments"] = _drain(thread["comments"], partial(next_thread_comments, thread["id"]))
        return pr

    def _list(self, start: str, end: str) -> list[int]:
        found: dict[int, str] = {}
        for state in dict.fromkeys(self.options.states):
            query = f"repo:{self._repo} is:pr {_STATE_QUALIFIERS[state]} created:{start}..{end} sort:created-asc"
            found.update(self._search(query))
        return sorted(found, key=lambda number: (found[number], number))

    def _search(self, query: str) -> dict[int, str]:
        matched: dict[int, str] = {}
        after = None
        while True:
            page = self._graphql(_search_query(bool(self._globs)), q=query, after=after)["search"]
            if page["issueCount"] > _SEARCH_CAP:
                raise ValueError(
                    f"{query!r} matches {page['issueCount']} pull requests but GitHub search returns"
                    f" at most {_SEARCH_CAP}. Narrow created_between."
                )
            for node in page["nodes"]:
                if self._touches_paths(node):
                    matched[node["number"]] = node["createdAt"]
            if not page["pageInfo"]["hasNextPage"]:
                return matched
            after = page["pageInfo"]["endCursor"]

    def _touches_paths(self, node: Json) -> bool:
        if not self._globs:
            return True
        files = node["files"]
        if any(self._wanted(item["path"]) for item in files["nodes"]):
            return True
        return files["pageInfo"]["hasNextPage"] and any(
            self._wanted(name) for name in self._pull_filenames(node["number"])
        )

    def _wanted(self, path: str) -> bool:
        return any(glob.fullmatch(path) for glob in self._globs)

    def _pull_filenames(self, number: int) -> Iterator[str]:
        for page in range(1, _MAX_FILE_PAGES + 1):
            batch = self._fetch(f"repos/{self._repo}/pulls/{number}/files", {"per_page": _FILES_PAGE, "page": page})
            yield from (item["filename"] for item in batch)
            if len(batch) < _FILES_PAGE:
                return
