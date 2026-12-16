import json
from pathlib import Path

import pytest

from evalminer.cases import FindingsReply
from evalminer.labelling import findings_ask
from evalminer.llm import Failed, Oracle, Pending
from evalminer.mining import drafts
from evalminer.spec import WorkflowSpec
from evalminer.store import Store
from tests.core.helpers import PAT, answer, episode, event, findings_spec, good_reply, pending_files

SPEC = WorkflowSpec.model_validate(findings_spec(Path("unused.jsonl")))
EP = episode("ep", [event("p1", 2, PAT, thread="t-1"), event("p2", 3, PAT, thread="t-2")])
DRAFTS, _ = drafts(EP, SPEC)

BAD_REPLIES = {
    "cited twice": (good_reply(["t-1", "t-1", "t-2"]), "draft t-1 appears 2 times, expected exactly once"),
    "missing draft": (good_reply(["t-1"]), "draft t-2 is in neither a finding's cites nor dropped"),
    "invented quote": (
        good_reply(["t-1", "t-2"], quote="this sentence was never said by anyone in the thread"),
        "finding 1: quote is not a verbatim span of a cited opening comment",
    ),
    "short quote": (good_reply(["t-1", "t-2"], quote="retry loop never backs"), "quote has 4 words, needs at least 8"),
    "correction that is not a candidate": (
        good_reply(["t-1", "t-2"], corrected_by="s1"),
        "finding 1: corrected_by s1 is not a candidate of any cited draft",
    ),
    "bad severity": (
        good_reply(["t-1", "t-2"], severity="urgent"),
        "finding 1: severity 'urgent' is not one of critical, high, medium, low",
    ),
    "unknown draft": (good_reply(["t-1", "t-2", "t-9"]), "unknown draft id t-9"),
    "four line statement": (
        {**good_reply(["t-1", "t-2"]), "findings": [{**good_reply(["t-1", "t-2"])["findings"][0], "statement": "one\ntwo\nthree\nfour"}]},
        "statement has 4 lines, needs exactly 5 non-empty lines",
    ),
}


def oracle(run_dir: Path, cache: Path) -> Oracle:
    return Oracle(run_dir, store=Store(cache))


@pytest.mark.parametrize("name", BAD_REPLIES)
def test_a_rejected_reply_goes_back_to_pending_with_its_reason_and_the_third_fails(tmp_path, name):
    reply, expected = BAD_REPLIES[name]
    ask = findings_ask(DRAFTS, EP, SPEC)
    run_dir, cache = tmp_path / "run", tmp_path / "cache"

    (first,) = oracle(run_dir, cache).ask([ask])
    assert isinstance(first, Pending)
    assert first.answer_path == (run_dir / "llm" / "answers" / f"{ask.key}.json").resolve()

    for attempt in (1, 2):
        answer(pending_files(run_dir)[0], reply)
        (outcome,) = oracle(run_dir, cache).ask([ask])
        assert isinstance(outcome, Pending)
        assert outcome.attempts == attempt
        assert expected in outcome.previous_error
        (record,) = pending_files(run_dir)
        assert record["attempts"] == attempt
        assert expected in record["previous_error"]
        assert not Path(record["answer_path"]).exists()
        assert (run_dir / "llm" / "rejected" / f"{ask.key}.{attempt}.json").exists()

    answer(pending_files(run_dir)[0], reply)
    (last,) = oracle(run_dir, cache).ask([ask])
    assert isinstance(last, Failed) and expected in last.reason
    assert (run_dir / "llm" / "rejected" / f"{ask.key}.3.json").exists()

    (again,) = oracle(run_dir, cache).ask([ask])
    assert isinstance(again, Failed)


def test_a_valid_answer_is_parsed_and_the_pending_file_is_removed(tmp_path):
    ask = findings_ask(DRAFTS, EP, SPEC)
    run_dir, cache = tmp_path / "run", tmp_path / "cache"
    oracle(run_dir, cache).ask([ask])
    answer(pending_files(run_dir)[0], good_reply(["t-1", "t-2"], corrected_by="s2"))

    (reply,) = oracle(run_dir, cache).ask([ask])
    assert isinstance(reply, FindingsReply)
    assert [(f.cites, f.corrected_by) for f in reply.findings] == [(["t-1", "t-2"], "s2")]
    assert pending_files(run_dir) == []


def test_an_accepted_answer_is_reused_from_the_cache_by_a_new_run_dir(tmp_path):
    ask = findings_ask(DRAFTS, EP, SPEC)
    cache = tmp_path / "cache"
    oracle(tmp_path / "one", cache).ask([ask])
    answer(pending_files(tmp_path / "one")[0], good_reply(["t-1", "t-2"]))
    oracle(tmp_path / "one", cache).ask([ask])

    (reply,) = oracle(tmp_path / "two", cache).ask([ask])
    assert isinstance(reply, FindingsReply)
    assert not (tmp_path / "two" / "llm" / "pending").exists()


def test_a_cached_reply_that_no_longer_passes_the_checks_is_asked_again(tmp_path):
    ask = findings_ask(DRAFTS, EP, SPEC)
    cache = tmp_path / "cache"
    Store(cache).put("llm", ask.key, good_reply(["t-1"]))
    (outcome,) = oracle(tmp_path / "run", cache).ask([ask])
    assert isinstance(outcome, Pending)


def test_the_key_changes_when_the_prompt_changes(tmp_path):
    other = WorkflowSpec.model_validate(
        findings_spec(Path("x"), label={**findings_spec(Path("x"))["label"], "prompt": "A different prompt.\n\n{episode}"})
    )
    assert findings_ask(DRAFTS, EP, SPEC).key != findings_ask(DRAFTS, EP, other).key


def test_pending_files_for_asks_that_are_no_longer_made_are_pruned(tmp_path):
    ask = findings_ask(DRAFTS, EP, SPEC)
    first = oracle(tmp_path / "run", tmp_path / "cache")
    first.ask([ask])
    stale = tmp_path / "run" / "llm" / "pending" / "stale.json"
    stale.write_text("{}")
    second = oracle(tmp_path / "run", tmp_path / "cache")
    second.ask([ask])
    second.prune()
    assert [p["key"] for p in pending_files(tmp_path / "run")] == [ask.key]


def test_store_memo_computes_once_and_survives_a_corrupt_file(tmp_path):
    store = Store(tmp_path)
    calls = []

    def compute():
        calls.append(1)
        return {"n": len(calls)}

    assert store.memo("ns", "key/with/slashes", compute) == {"n": 1}
    assert store.memo("ns", "key/with/slashes", compute) == {"n": 1}
    assert len(calls) == 1
    for path in (tmp_path / "ns").glob("*.json"):
        path.write_text("{not json")
    assert store.memo("ns", "key/with/slashes", compute) == {"n": 2}
    assert json.loads(next((tmp_path / "ns").glob("*.json")).read_text()) == {"n": 2}
