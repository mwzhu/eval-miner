"""Reads real pull requests through `gh`. Deselected by default; run with `-m live`.

EVALMINER_EXPECTED is a JSON list of {repo, pr, head_sha, base_sha}, or a path to a file that holds
one. EVALMINER_LIVE_REPO picks which repository's entries run. EVALMINER_CACHE overrides the cache
dir, which must stay outside the repository.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from evalminer.sources.github import GithubPulls, gh_fetch

pytestmark = pytest.mark.live

CALL_BUDGET = 300


def expected_for(repo: str) -> list[dict[str, Any]]:
    raw = os.environ.get("EVALMINER_EXPECTED", "")
    if not raw:
        pytest.skip("EVALMINER_EXPECTED is not set")
    entries = json.loads(raw if raw.lstrip().startswith("[") else Path(raw).read_text())
    return [entry for entry in entries if entry["repo"] == repo]


def test_expected_head_is_a_state_and_pin_returns_the_expected_base() -> None:
    repo = os.environ.get("EVALMINER_LIVE_REPO")
    if not repo:
        pytest.skip("EVALMINER_LIVE_REPO is not set")
    entries = expected_for(repo)
    assert entries, f"no expected entries for {repo}"
    cache = Path(os.environ.get("EVALMINER_CACHE", "~/.cache/evalminer")).expanduser()
    calls = 0

    def counted(endpoint: str, fields: Any) -> Any:
        nonlocal calls
        calls += 1
        return gh_fetch(endpoint, fields)

    options = {"repo": repo, "created_between": ["2000-01-01T00:00:00Z", "2100-01-01T00:00:00Z"]}
    pulls = GithubPulls(options, cache, fetch=counted)

    wrong: list[str] = []
    for entry in entries:
        episode = pulls.load(f"{repo.replace('/', '--')}--{entry['pr']}")
        by_id = {state.id: state for state in episode.states}
        if entry["head_sha"] not in by_id:
            wrong.append("head is not a state")
            continue
        if pulls.pin(episode, by_id[entry["head_sha"]])["base_sha"] != entry["base_sha"]:
            wrong.append("base differs")

    print(f"entries={len(entries)} wrong={len(wrong)} api_calls={calls}")
    assert wrong == []
    assert calls < CALL_BUDGET
