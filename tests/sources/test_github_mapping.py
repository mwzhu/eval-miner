from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from evalminer.sources import Unpinnable, make_source
from evalminer.sources.github import GhError, GithubPulls
from evalminer.spec import PluginRef, SpecError
from evalminer.timeline import Actor, State

from .fakegh import (
    FakeGithub,
    author,
    comment,
    commit,
    conversation,
    file,
    oid,
    pull,
    review,
    thread,
)

REPO = "acme/infra"
EPISODE = "acme--infra--7"
WINDOW = ["2026-10-16T00:00:00Z", "2026-11-13T23:59:59Z"]

DANA = author("dana")
ERIN = author("erin")
BOT = author("scanner", "Bot")


def source(fake: FakeGithub, tmp_path: Path, **options: Any) -> GithubPulls:
    return GithubPulls({"repo": REPO, "created_between": WINDOW, **options}, tmp_path, fetch=fake)


def at(day: int, hour: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, tzinfo=UTC)


def basic_pull(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "commits": [
            commit(1, "add vault", "2026-11-01T10:00:00Z"),
            commit(2, "Merge branch 'main'", "2026-11-01T12:00:00Z", parents=2),
            commit(3, "fix retention", "2026-11-02T15:00:00Z"),
        ],
        "threads": [
            thread(
                "T1",
                comment(101, "retention is too short for audit", BOT, original=1),
                comment(102, "will fix", DANA, at="2026-11-02T11:00:00Z"),
                original_line=10,
                line=None,
                resolved=True,
                outdated=True,
            )
        ],
    }
    return pull(**{**fields, **overrides})


BASIC_FILES = {
    1: [file("infra/main.tf", "@@ -0,0 +1 @@\n+retention = 7"), file("logo.png", None)],
    3: [file("infra/main.tf", "@@ -1 +1 @@\n-retention = 7\n+retention = 30")],
}


def loaded(tmp_path: Path, **options: Any):
    fake = FakeGithub(pulls=[basic_pull()], commit_files=BASIC_FILES)
    return fake, source(fake, tmp_path, **options).load(EPISODE)


def test_states_follow_commit_order_with_ids_and_ordinals(tmp_path: Path) -> None:
    _, episode = loaded(tmp_path)

    assert [(s.id, s.ordinal, s.at, s.summary) for s in episode.states] == [
        (oid(1), 0, at(1, 10), "add vault"),
        (oid(2), 1, at(1, 12), "Merge branch 'main'"),
        (oid(3), 2, at(2, 15), "fix retention"),
    ]


def test_commit_changes_keep_patchless_files_and_merge_commits_have_none(tmp_path: Path) -> None:
    _, episode = loaded(tmp_path)
    first, merge, last = episode.states

    assert first.changes == {"infra/main.tf": "@@ -0,0 +1 @@\n+retention = 7", "logo.png": ""}
    assert last.changes == {"infra/main.tf": "@@ -1 +1 @@\n-retention = 7\n+retention = 30"}
    assert merge.changes == {}
    assert merge.attrs == {"merge": True}
    assert first.attrs == {}


def test_patches_are_cut_to_max_patch_chars(tmp_path: Path) -> None:
    _, episode = loaded(tmp_path, max_patch_chars=10)

    assert episode.states[0].changes["infra/main.tf"] == "@@ -0,0 +1"


def test_merge_commits_are_never_fetched(tmp_path: Path) -> None:
    fake, _ = loaded(tmp_path)

    fetched = [endpoint for endpoint, _ in fake.calls if "/commits/" in endpoint]
    assert fetched == [f"repos/{REPO}/commits/{oid(1)}", f"repos/{REPO}/commits/{oid(3)}"]


def test_no_commit_calls_without_a_thread_opened_before_the_pull_request_ended(tmp_path: Path) -> None:
    quiet = pull(commits=[commit(1), commit(3)], reviews=[review(5, "APPROVED", ERIN, on=3)])
    late = pull(
        8,
        commits=[commit(1)],
        threads=[thread("T9", comment(901, "late note", ERIN, at="2026-11-04T10:00:00Z", original=1))],
    )
    fake = FakeGithub(pulls=[quiet, late])
    pulls = source(fake, tmp_path)

    first, second = pulls.load("acme--infra--7"), pulls.load("acme--infra--8")

    assert fake.rest_calls("/commits/") == []
    assert [s.changes for s in first.states + second.states] == [{}, {}, {}]


def test_thread_comments_share_one_thread_and_only_the_opener_carries_the_state(tmp_path: Path) -> None:
    _, episode = loaded(tmp_path)

    opener, reply = episode.events[0], episode.events[1]
    assert (opener.id, reply.id) == ("ic-101", "ic-102")
    assert (opener.thread, reply.thread) == ("t-101", "t-101")
    assert (opener.kind, reply.kind) == ("inline_comment", "inline_comment")
    assert (opener.subject, reply.subject) == (oid(1), None)
    assert opener.unit == "infra/main.tf" and reply.unit == "infra/main.tf"
    assert opener.anchor == "10"
    assert opener.attrs == {"diff_hunk": "@@ hunk 101 @@\n+line", "resolved": True, "outdated": True}
    assert reply.attrs == {}
    assert opener.url == "https://example.test/c/101"
    assert opener.body == "retention is too short for audit"


def test_anchor_falls_back_to_the_current_line_and_to_none_for_file_comments(tmp_path: Path) -> None:
    pr = pull(
        commits=[commit(1)],
        threads=[
            thread("A", comment(1, "on a line", ERIN, original=1), line=33, original_line=None),
            thread("B", comment(2, "on the file", ERIN, original=1), line=None, original_line=None),
        ],
    )
    fake = FakeGithub(pulls=[pr], commit_files={1: []})

    episode = source(fake, tmp_path).load(EPISODE)

    assert [e.anchor for e in episode.events] == ["33", None]


def test_an_opener_on_a_commit_outside_the_pull_request_has_no_subject(tmp_path: Path) -> None:
    pr = pull(
        commits=[commit(1)],
        threads=[
            thread("A", comment(1, "force pushed away", ERIN, original=555)),
            thread("B", comment(2, "no original commit", ERIN, original=None)),
        ],
    )
    fake = FakeGithub(pulls=[pr], commit_files={1: []})

    episode = source(fake, tmp_path).load(EPISODE)

    assert [(e.id, e.subject) for e in episode.events] == [("ic-1", None), ("ic-2", None)]


def test_reviews_carry_their_state_commit_and_edit_time(tmp_path: Path) -> None:
    pr = basic_pull(
        reviews=[
            review(9, "CHANGES_REQUESTED", ERIN, at="2026-11-02T09:00:00Z", on=1, body="no", edited="2026-11-02T09:30:00Z"),
            review(10, "APPROVED", ERIN, at="2026-11-03T09:00:00Z", on=3),
            review(11, "DISMISSED", ERIN, at="2026-11-03T10:00:00Z", on=999),
            review(12, "COMMENTED", ERIN, at="2026-11-03T11:00:00Z"),
        ]
    )
    pr["reviews"].append({**review(13, "PENDING", ERIN), "submittedAt": None})
    fake = FakeGithub(pulls=[pr], commit_files=BASIC_FILES)

    reviews = [e for e in source(fake, tmp_path).load(EPISODE).events if e.kind == "review"]

    assert [(e.id, e.attrs, e.subject) for e in reviews] == [
        ("rv-9", {"state": "CHANGES_REQUESTED"}, oid(1)),
        ("rv-10", {"state": "APPROVED"}, oid(3)),
        ("rv-11", {"state": "DISMISSED"}, None),
        ("rv-12", {"state": "COMMENTED"}, None),
    ]
    assert reviews[0].body == "no"
    assert reviews[0].edited_at == at(2, 9).replace(minute=30)
    assert reviews[0].url == "https://example.test/r/9"
    assert reviews[1].edited_at is None


def test_actor_kinds_come_from_the_graphql_type_name(tmp_path: Path) -> None:
    pr = basic_pull(
        conversation=[
            conversation(31, "plan output attached", None),
            conversation(32, "thanks", author("atlantis", "Bot"), at="2026-11-02T09:00:00Z"),
        ]
    )
    fake = FakeGithub(pulls=[pr], commit_files=BASIC_FILES)

    episode = source(fake, tmp_path).load(EPISODE)

    actors = {e.id: e.actor for e in episode.events}
    assert actors["ic-101"] == Actor(id="scanner", kind="agent")
    assert actors["ic-102"] == Actor(id="dana", kind="person")
    assert actors["cc-32"] == Actor(id="atlantis", kind="agent")
    assert actors["cc-31"] == Actor(id="ghost", kind="system")
    assert episode.owner == Actor(id="dana", kind="person")
    assert [e.kind for e in episode.events if e.id.startswith("cc-")] == ["conversation_comment"] * 2


def test_a_deleted_pull_request_author_becomes_the_ghost_system_actor(tmp_path: Path) -> None:
    pr = pull(commits=[commit(1)])
    pr["author"] = None
    fake = FakeGithub(pulls=[pr])

    assert source(fake, tmp_path).load(EPISODE).owner == Actor(id="ghost", kind="system")


def test_events_are_sorted_by_time_across_kinds(tmp_path: Path) -> None:
    pr = basic_pull(
        reviews=[review(9, "COMMENTED", ERIN, at="2026-11-02T10:30:00Z")],
        conversation=[conversation(31, "first", DANA, at="2026-11-02T09:00:00Z")],
    )
    fake = FakeGithub(pulls=[pr], commit_files=BASIC_FILES)

    episode = source(fake, tmp_path).load(EPISODE)

    assert [e.id for e in episode.events] == ["cc-31", "ic-101", "rv-9", "ic-102"]


def test_edit_times_are_kept_on_comments(tmp_path: Path) -> None:
    pr = pull(
        commits=[commit(1)],
        threads=[thread("A", comment(1, "edited later", ERIN, original=1, edited="2026-11-05T00:00:00Z"))],
    )
    fake = FakeGithub(pulls=[pr], commit_files={1: []})

    event = source(fake, tmp_path).load(EPISODE).events[0]

    assert event.edited_at == datetime(2026, 11, 5, tzinfo=UTC)


def test_a_merged_pull_request_closes_when_it_merged(tmp_path: Path) -> None:
    pr = basic_pull(merged="2026-11-03T12:00:00Z", closed="2026-11-03T12:00:05Z")
    fake = FakeGithub(pulls=[pr], commit_files=BASIC_FILES)

    episode = source(fake, tmp_path).load(EPISODE)

    assert episode.terminal == "merged"
    assert episode.closed_at == at(3, 12)
    assert episode.opened_at == datetime(2026, 11, 1, 9, tzinfo=UTC)
    assert episode.url == "https://example.test/pull/7"
    assert episode.id == EPISODE


def test_a_closed_unmerged_pull_request_closes_when_it_was_closed(tmp_path: Path) -> None:
    pr = basic_pull(merged=None, closed="2026-11-04T08:00:00Z")
    fake = FakeGithub(pulls=[pr], commit_files=BASIC_FILES)

    episode = source(fake, tmp_path).load(EPISODE)

    assert episode.terminal == "closed"
    assert episode.closed_at == at(4, 8)


def test_episode_attrs_describe_the_pull_request(tmp_path: Path) -> None:
    _, episode = loaded(tmp_path)

    assert episode.attrs == {
        "number": 7,
        "repo": REPO,
        "title": "Add vault 7",
        "base_branch": "main",
        "base_oid": oid(900),
        "additions": 12,
        "deletions": 3,
        "changed_files": 2,
    }


def test_a_finished_pull_request_is_cached_and_never_fetched_twice(tmp_path: Path) -> None:
    fake, first = loaded(tmp_path)
    calls_after_first_load = len(fake.calls)

    second = source(fake, tmp_path).load(EPISODE)

    assert second == first
    assert len(fake.calls) == calls_after_first_load


def test_an_open_pull_request_has_no_end_and_is_not_cached(tmp_path: Path) -> None:
    fake = FakeGithub(pulls=[pull(commits=[commit(1)], merged=None, closed=None)])
    pulls = source(fake, tmp_path)

    episode = pulls.load(EPISODE)
    pulls.load(EPISODE)

    assert (episode.terminal, episode.closed_at) == (None, None)
    assert len(fake.graphql_calls()) == 2


def test_episode_ids_of_another_repository_are_refused(tmp_path: Path) -> None:
    pulls = source(FakeGithub(), tmp_path)

    for bad in ("other--repo--7", "acme--infra--x", "acme--infra--"):
        with pytest.raises(ValueError):
            pulls.load(bad)


def test_a_missing_pull_request_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(LookupError):
        source(FakeGithub(), tmp_path).load(EPISODE)


def test_every_connection_is_read_to_the_last_page(tmp_path: Path) -> None:
    commits = [commit(n, f"c{n}", f"2026-11-01T{9 + n:02d}:00:00Z") for n in range(1, 6)]
    threads = [
        thread(f"T{n}", comment(100 + n, f"thread {n}", ERIN, at=f"2026-11-02T0{n}:00:00Z", original=n), path=f"f{n}.tf")
        for n in range(1, 6)
    ]
    reviews = [review(200 + n, "COMMENTED", ERIN, at=f"2026-11-02T1{n}:00:00Z") for n in range(1, 4)]
    chat = [conversation(300 + n, f"chat {n}", DANA, at=f"2026-11-02T2{n}:00:00Z") for n in range(1, 4)]
    fake = FakeGithub(
        pulls=[pull(commits=commits, threads=threads, reviews=reviews, conversation=chat)],
        commit_files={n: [] for n in range(1, 6)},
        page_size=2,
    )

    episode = source(fake, tmp_path).load(EPISODE)

    assert [s.id for s in episode.states] == [oid(n) for n in range(1, 6)]
    assert [e.id for e in episode.events if e.kind == "inline_comment"] == [f"ic-10{n}" for n in range(1, 6)]
    assert [e.id for e in episode.events if e.kind == "review"] == ["rv-201", "rv-202", "rv-203"]
    assert [e.id for e in episode.events if e.kind == "conversation_comment"] == ["cc-301", "cc-302", "cc-303"]
    assert [e.subject for e in episode.events if e.kind == "inline_comment"] == [oid(n) for n in range(1, 6)]


def test_follow_up_pages_ask_only_for_the_connection_that_has_more(tmp_path: Path) -> None:
    commits = [commit(n) for n in range(1, 4)]
    fake = FakeGithub(pulls=[pull(commits=commits)], page_size=2)

    source(fake, tmp_path).load(EPISODE)

    queries = [fields["query"] for fields in fake.graphql_calls()]
    assert len(queries) == 2
    assert "reviewThreads(first" in queries[0] and "reviewThreads(first" not in queries[1]
    assert "commits(first" in queries[1]
    assert fake.graphql_calls()[1]["after"] == "2"


def test_a_thread_with_more_comments_than_one_page_is_read_in_full(tmp_path: Path) -> None:
    replies = [comment(110 + n, f"reply {n}", DANA, at=f"2026-11-02T1{n}:00:00Z") for n in range(1, 5)]
    pr = pull(commits=[commit(1)], threads=[thread("TL", comment(101, "opening", ERIN, original=1), *replies)])
    fake = FakeGithub(pulls=[pr], commit_files={1: []}, page_size=2)

    episode = source(fake, tmp_path).load(EPISODE)

    assert [e.id for e in episode.events] == ["ic-101", "ic-111", "ic-112", "ic-113", "ic-114"]
    assert {e.thread for e in episode.events} == {"t-101"}


def test_pin_returns_the_merge_base_from_the_comparison(tmp_path: Path) -> None:
    fake = FakeGithub(
        pulls=[basic_pull()],
        commit_files=BASIC_FILES,
        compares={(900, 3): (800, [])},
    )
    pulls = source(fake, tmp_path)
    episode = pulls.load(EPISODE)

    pin = pulls.pin(episode, episode.states[2])

    assert pin == {"repo": REPO, "head_sha": oid(3), "base_sha": oid(800)}


def test_pin_is_read_from_disk_the_second_time(tmp_path: Path) -> None:
    fake = FakeGithub(pulls=[basic_pull()], commit_files=BASIC_FILES, compares={(900, 3): (800, [])})
    pulls = source(fake, tmp_path)
    episode = pulls.load(EPISODE)
    pulls.pin(episode, episode.states[2])
    before = len(fake.calls)

    again = source(fake, tmp_path).pin(episode, episode.states[2])

    assert again["base_sha"] == oid(800)
    assert len(fake.calls) == before


def test_pin_is_unpinnable_when_github_cannot_compare(tmp_path: Path) -> None:
    fake = FakeGithub(pulls=[basic_pull()], commit_files=BASIC_FILES)
    pulls = source(fake, tmp_path)
    episode = pulls.load(EPISODE)

    with pytest.raises(Unpinnable, match="cannot compare"):
        pulls.pin(episode, episode.states[2])


def test_a_server_error_while_pinning_is_not_a_verdict_on_the_state(tmp_path: Path) -> None:
    fake = FakeGithub(
        pulls=[basic_pull()],
        commit_files=BASIC_FILES,
        failures={"/compare/": GhError("Bad Gateway (HTTP 502)", 502)},
    )
    pulls = source(fake, tmp_path)
    episode = pulls.load(EPISODE)

    with pytest.raises(GhError):
        pulls.pin(episode, episode.states[2])


def test_pin_refuses_shas_that_are_not_lowercase_forty_hex(tmp_path: Path) -> None:
    fake = FakeGithub(pulls=[basic_pull()], commit_files=BASIC_FILES)
    pulls = source(fake, tmp_path)
    episode = pulls.load(EPISODE)

    for bad in ("abc123", oid(0xABC).upper()):
        with pytest.raises(Unpinnable):
            pulls.pin(episode, State(id=bad, ordinal=9, at=at(2)))
    assert fake.rest_calls("/compare/") == []


def test_pin_refuses_a_merge_base_that_is_not_a_sha(tmp_path: Path) -> None:
    fake = FakeGithub(pulls=[basic_pull()], commit_files=BASIC_FILES, compares={(900, 3): (800, [])})
    original = fake._rest

    def corrupt(endpoint: str, fields: dict[str, Any]) -> Any:
        body = original(endpoint, fields)
        if "/compare/" in endpoint:
            body["merge_base_commit"]["sha"] = "HEAD~1"
        return body

    fake._rest = corrupt  # type: ignore[method-assign]
    pulls = source(fake, tmp_path)
    episode = pulls.load(EPISODE)

    with pytest.raises(Unpinnable, match="merge base"):
        pulls.pin(episode, episode.states[2])
    assert not list((tmp_path / "github").rglob("merge-base-*"))


def material_fake(files: list[dict[str, str]]) -> FakeGithub:
    return FakeGithub(
        pulls=[basic_pull()],
        commit_files=BASIC_FILES,
        compares={(900, 3): (800, []), (800, 3): (800, files)},
    )


def test_material_returns_requested_units_cut_to_four_times_the_patch_limit(tmp_path: Path) -> None:
    long_patch = "x" * 50
    fake = material_fake([file("a.tf", long_patch), file("b.tf", "short"), file("c.bin", None)])
    pulls = source(fake, tmp_path, max_patch_chars=5)
    episode = pulls.load(EPISODE)
    last = episode.states[2]

    assert pulls.material(episode, last, ["a.tf", "c.bin", "missing.tf"]) == {"a.tf": "x" * 20, "c.bin": ""}
    assert pulls.material(episode, last, []) == {"a.tf": "x" * 20, "b.tf": "short", "c.bin": ""}


def test_material_compares_from_the_merge_base_and_is_cached(tmp_path: Path) -> None:
    fake = material_fake([file("a.tf", "p")])
    pulls = source(fake, tmp_path)
    episode = pulls.load(EPISODE)
    pulls.material(episode, episode.states[2], ["a.tf"])
    before = len(fake.calls)

    again = source(fake, tmp_path).material(episode, episode.states[2], ["a.tf"])

    assert again == {"a.tf": "p"}
    assert len(fake.calls) == before
    assert [e for e, _ in fake.calls if "/compare/" in e] == [
        f"repos/{REPO}/compare/{oid(900)}...{oid(3)}",
        f"repos/{REPO}/compare/{oid(800)}...{oid(3)}",
    ]


def test_material_lists_a_large_diff_in_one_call(tmp_path: Path) -> None:
    files = [file(f"dir/f{n:03}.tf", f"patch {n}") for n in range(130)]
    fake = material_fake(files)
    pulls = source(fake, tmp_path)
    episode = pulls.load(EPISODE)

    got = pulls.material(episode, episode.states[2], [])

    assert len(got) == 130
    assert got["dir/f129.tf"] == "patch 129"
    assert len(fake.rest_calls(f"compare/{oid(800)}")) == 1


def test_material_is_unpinnable_when_github_may_have_cut_the_file_list(tmp_path: Path) -> None:
    fake = material_fake([file(f"f{n:03}.tf") for n in range(350)])
    pulls = source(fake, tmp_path)
    episode = pulls.load(EPISODE)

    with pytest.raises(Unpinnable, match="at least 300 files"):
        pulls.material(episode, episode.states[2], [])
    assert not list((tmp_path / "github").rglob("material-*"))


def test_commit_changes_are_read_across_pages(tmp_path: Path) -> None:
    files = [file(f"dir/f{n:03}.tf", f"patch {n}") for n in range(130)]
    fake = FakeGithub(pulls=[basic_pull()], commit_files={1: files, 3: []})

    episode = source(fake, tmp_path).load(EPISODE)

    assert len(episode.states[0].changes) == 130
    assert episode.states[0].changes["dir/f129.tf"] == "patch 129"
    assert [f["page"] for f in fake.rest_calls(f"/commits/{oid(1)}")] == [1, 2]


def test_commit_changes_stop_when_the_server_repeats_a_page(tmp_path: Path) -> None:
    files = [file(f"f{n:03}.tf") for n in range(100)]
    fake = FakeGithub(pulls=[basic_pull()], commit_files={1: files, 3: []})
    original = fake._rest

    def ignore_page(endpoint: str, fields: dict[str, Any]) -> Any:
        return original(endpoint, {**fields, "page": 1})

    fake._rest = ignore_page  # type: ignore[method-assign]

    episode = source(fake, tmp_path).load(EPISODE)

    assert len(episode.states[0].changes) == 100
    assert len(fake.rest_calls(f"/commits/{oid(1)}")) == 2


def test_material_is_unpinnable_when_the_comparison_is_missing(tmp_path: Path) -> None:
    fake = FakeGithub(pulls=[basic_pull()], commit_files=BASIC_FILES, compares={(900, 3): (800, [])})
    pulls = source(fake, tmp_path)
    episode = pulls.load(EPISODE)

    with pytest.raises(Unpinnable):
        pulls.material(episode, episode.states[2], [])


def pr_node(number: int, created: str, *paths: str, more_files: bool = False) -> dict[str, Any]:
    return {
        "number": number,
        "createdAt": created,
        "files": {"pageInfo": {"hasNextPage": more_files}, "nodes": [{"path": p} for p in paths]},
    }


SEARCHES = {
    "is:merged": [pr_node(3, "2026-10-20T00:00:00Z", "docs/a.md"), pr_node(1, "2026-10-17T00:00:00Z", "terraform/main.tf")],
    "is:closed is:unmerged": [pr_node(2, "2026-10-18T00:00:00Z", "terraform/configurations/x/main.tf")],
}


def test_discover_lists_requested_states_oldest_first(tmp_path: Path) -> None:
    fake = FakeGithub(searches={"is:merged": SEARCHES["is:merged"], "is:closed is:unmerged": SEARCHES["is:closed is:unmerged"]})

    both = source(fake, tmp_path, states=["merged", "closed"]).discover()
    merged_only = source(fake, tmp_path / "other").discover()

    assert both == ["acme--infra--1", "acme--infra--2", "acme--infra--3"]
    assert merged_only == ["acme--infra--1", "acme--infra--3"]


def test_discover_searches_the_window_and_never_asks_for_open_pull_requests(tmp_path: Path) -> None:
    fake = FakeGithub(searches=SEARCHES)

    source(fake, tmp_path, states=["merged", "closed"]).discover()

    queries = [fields["q"] for fields in fake.graphql_calls()]
    assert queries == [
        "repo:acme/infra is:pr is:merged created:2026-10-16T00:00:00Z..2026-11-13T23:59:59Z sort:created-asc",
        "repo:acme/infra is:pr is:closed is:unmerged created:2026-10-16T00:00:00Z..2026-11-13T23:59:59Z sort:created-asc",
    ]
    assert all("files(first" not in fields["query"] for fields in fake.graphql_calls())


def test_discover_applies_the_limit_after_ordering(tmp_path: Path) -> None:
    fake = FakeGithub(searches=SEARCHES)

    ids = source(fake, tmp_path, states=["merged", "closed"], limit=2).discover()

    assert ids == ["acme--infra--1", "acme--infra--2"]


def test_discover_reads_every_search_page(tmp_path: Path) -> None:
    nodes = [pr_node(n, f"2026-10-{16 + n:02d}T00:00:00Z") for n in range(1, 6)]
    fake = FakeGithub(searches={"is:merged": nodes}, page_size=2)

    ids = source(fake, tmp_path).discover()

    assert ids == [f"acme--infra--{n}" for n in range(1, 6)]
    assert len(fake.graphql_calls()) == 3


def test_discover_keeps_only_pull_requests_that_touch_the_paths(tmp_path: Path) -> None:
    nodes = [
        pr_node(1, "2026-10-17T00:00:00Z", "terraform/main.tf"),
        pr_node(2, "2026-10-18T00:00:00Z", "terraform/configurations/x/y/z.tf"),
        pr_node(3, "2026-10-19T00:00:00Z", "docs/readme.md", "src/terraform.tf"),
        pr_node(4, "2026-10-20T00:00:00Z", "terraform/readme.md"),
        pr_node(5, "2026-10-21T00:00:00Z", "docs/readme.md", more_files=True),
        pr_node(6, "2026-10-22T00:00:00Z", "docs/readme.md", more_files=True),
    ]
    late = [file("docs/other.md")] * 100 + [file("terraform/late.tf")]
    fake = FakeGithub(
        searches={"is:merged": nodes},
        pull_files={5: late, 6: [file("docs/other.md")]},
    )

    ids = source(fake, tmp_path, paths=["terraform/**/*.tf"]).discover()

    assert ids == ["acme--infra--1", "acme--infra--2", "acme--infra--5"]
    assert "files(first" in fake.graphql_calls()[0]["query"]
    assert [f["page"] for f in fake.rest_calls("/pulls/5/files")] == [1, 2]


def test_a_star_stays_inside_one_directory_and_a_trailing_slash_means_the_tree(tmp_path: Path) -> None:
    nodes = [
        pr_node(1, "2026-10-17T00:00:00Z", "a/b.tf"),
        pr_node(2, "2026-10-18T00:00:00Z", "a/b/c.tf"),
        pr_node(3, "2026-10-19T00:00:00Z", "docs/x/y.md"),
    ]
    fake = FakeGithub(searches={"is:merged": nodes})

    assert source(fake, tmp_path / "1", paths=["a/*.tf"]).discover() == ["acme--infra--1"]
    assert source(fake, tmp_path / "2", paths=["docs/"]).discover() == ["acme--infra--3"]
    assert source(fake, tmp_path / "3", paths=["a?b.tf", "**/c.tf"]).discover() == ["acme--infra--2"]


def test_discover_refuses_a_window_github_search_would_truncate(tmp_path: Path) -> None:
    fake = FakeGithub(searches={"is:merged": [pr_node(1, "2026-10-17T00:00:00Z")]}, issue_count=1200)

    with pytest.raises(ValueError, match="Narrow created_between"):
        source(fake, tmp_path).discover()


def test_the_listing_is_cached(tmp_path: Path) -> None:
    fake = FakeGithub(searches=SEARCHES)
    first = source(fake, tmp_path).discover()
    before = len(fake.calls)

    second = source(fake, tmp_path).discover()

    assert second == first
    assert len(fake.calls) == before


def test_a_different_window_is_a_different_listing(tmp_path: Path) -> None:
    fake = FakeGithub(searches=SEARCHES)
    source(fake, tmp_path).discover()
    before = len(fake.calls)

    source(fake, tmp_path, created_between=["2026-10-01T00:00:00Z", "2026-10-31T00:00:00Z"]).discover()

    assert len(fake.calls) > before


def test_options_default_to_merged_pull_requests_and_six_thousand_chars() -> None:
    pulls = GithubPulls({"repo": REPO, "created_between": WINDOW}, Path("unused"), fetch=FakeGithub())

    assert pulls.options.states == ("merged",)
    assert pulls.options.max_patch_chars == 6000
    assert pulls.options.paths == ()
    assert pulls.options.limit is None


@pytest.mark.parametrize(
    "bad",
    [
        {"unknown": 1},
        {"repo": "no-slash"},
        {"states": []},
        {"states": ["open"]},
        {"created_between": ["2026-10-16T00:00:00", "2026-11-13T00:00:00"]},
        {"created_between": ["2026-11-13T00:00:00Z", "2026-10-16T00:00:00Z"]},
        {"created_between": ["2026-10-16T00:00:00Z"]},
        {"limit": 0},
        {"max_patch_chars": 0},
    ],
)
def test_bad_options_are_a_spec_error(bad: dict[str, Any]) -> None:
    options = {"repo": REPO, "created_between": WINDOW, **bad}

    with pytest.raises(SpecError):
        GithubPulls(options, Path("unused"), fetch=FakeGithub())


def test_the_registry_builds_this_source(tmp_path: Path) -> None:
    built = make_source(PluginRef(kind="github_pulls", options={"repo": REPO, "created_between": WINDOW}), tmp_path)

    assert (built.options.repo, built.options.states) == (REPO, ("merged",))
