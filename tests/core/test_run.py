import json
import shlex
import sys
from pathlib import Path

import pytest

from evalminer.cli import main
from evalminer.sources.timeline_jsonl import TimelineJsonl
from evalminer.spec import SpecError
from evalminer.timeline import Actor
from tests.core.helpers import (
    BOT,
    OLIVIA,
    PAT,
    answer,
    claim_ids,
    draft_ids,
    episode,
    event,
    findings_spec,
    good_reply,
    ledger,
    pending_files,
    run_cli,
    verdict_spec,
    write_jsonl,
    write_spec,
)

FAKE_LLM = Path(__file__).with_name("fake_llm.py")
QUINN = Actor(id="quinn", kind="person")


def exec_args(mode: str) -> tuple[str, ...]:
    return "--llm", "exec", "--llm-cmd", shlex.join([sys.executable, str(FAKE_LLM), mode])


@pytest.fixture
def work(tmp_path):
    return tmp_path / "run", tmp_path / "cache"


def test_the_pin_is_the_state_an_outside_person_raised_it_on(tmp_path, work):
    run_dir, cache = work
    ep = episode(
        "ep1",
        [
            event("a1", 2, BOT, thread="t-bot", subject="s0"),
            event("p1", 12, PAT, thread="t-p1", subject="s1"),
            event("p2", 13, PAT, thread="t-p2", subject="s1"),
        ],
    )
    spec = write_spec(tmp_path / "spec.yaml", findings_spec(write_jsonl(tmp_path / "eps.jsonl", [ep])))

    assert run_cli(spec, run_dir, cache) == 75
    (pending,) = pending_files(run_dir)
    assert draft_ids(pending) == ["t-bot", "t-p1", "t-p2"]
    answer(pending, good_reply(["t-bot", "t-p1", "t-p2"], corrected_by="s2"))

    assert run_cli(spec, run_dir, cache) == 0
    (row,) = ledger(run_dir)
    assert (row["status"], row["case_id"], row["state_id"]) == ("admitted", "ep1--s1", "s1")
    assert row["pin"] == {"episode_id": "ep1", "state_id": "s1"}
    (claim,) = row["claims"]
    assert (claim["id"], claim["backing"], claim["corrected_by"]) == ("f-c5f642c62677", "person", "s2")
    assert row["dropped"] == []
    written = json.loads((run_dir / "out" / "cases.json").read_text())
    assert written["run_info"] == {"spec": "test-findings", "spec_version": 1, "cases": 1}
    assert [c["id"] for c in written["cases"]] == ["ep1--s1"]


def test_an_episode_with_only_unfixable_agent_drafts_is_skipped_and_asks_nothing(tmp_path, work):
    run_dir, cache = work
    ep = episode("ep3", [event("b1", 12, BOT, thread="t-bot", subject="s2")])
    spec = write_spec(tmp_path / "spec.yaml", findings_spec(write_jsonl(tmp_path / "eps.jsonl", [ep])))

    assert run_cli(spec, run_dir, cache) == 3
    assert pending_files(run_dir) == []
    assert not (run_dir / "PENDING.md").exists()
    assert not (run_dir / "out").exists()
    (row,) = ledger(run_dir)
    assert (row["status"], row["reason"]) == ("skipped", "all drafts dropped")
    assert row["dropped"] == [{"draft": "t-bot", "reason": "no later change could have fixed it"}]


def test_batch_run_stops_with_pending_asks_resumes_and_then_changes_nothing(tmp_path, work, capsys):
    run_dir, cache = work
    eps = [episode(name, [event(f"p-{name}", 2, PAT, thread=f"t-{name}")]) for name in ("ep-a", "ep-b", "ep-c")]
    spec = write_spec(tmp_path / "spec.yaml", findings_spec(write_jsonl(tmp_path / "eps.jsonl", eps)))

    assert run_cli(spec, run_dir, cache) == 75
    assert "3 model asks pending" in capsys.readouterr().out
    pending = pending_files(run_dir)
    assert len(pending) == 3
    assert sorted(draft_ids(p)[0] for p in pending) == ["t-ep-a", "t-ep-b", "t-ep-c"]
    listing = (run_dir / "PENDING.md").read_text()
    assert all(p["key"][:12] in listing for p in pending)
    assert not (run_dir / "out").exists()
    assert [r["status"] for r in ledger(run_dir)] == ["pending", "pending", "pending"]

    for p in pending:
        answer(p, good_reply(draft_ids(p)))
    assert run_cli(spec, run_dir, cache) == 0
    assert [(r["status"], r["case_id"]) for r in ledger(run_dir)] == [
        ("admitted", "ep-a--s0"),
        ("admitted", "ep-b--s0"),
        ("admitted", "ep-c--s0"),
    ]
    assert not (run_dir / "PENDING.md").exists()

    def snapshot() -> dict[str, bytes]:
        files = [run_dir / "ledger.jsonl", *sorted((run_dir / "out").rglob("*"))]
        return {str(p): p.read_bytes() for p in files if p.is_file()}

    before = snapshot()
    assert len(before) == 2
    assert run_cli(spec, run_dir, cache) == 0
    assert snapshot() == before


def test_a_new_run_dir_reuses_answers_from_the_shared_cache(tmp_path):
    cache = tmp_path / "cache"
    ep = episode("ep", [event("p1", 2, PAT, thread="t-p")])
    spec = write_spec(tmp_path / "spec.yaml", findings_spec(write_jsonl(tmp_path / "eps.jsonl", [ep])))
    assert run_cli(spec, tmp_path / "one", cache) == 75
    answer(pending_files(tmp_path / "one")[0], good_reply(["t-p"]))
    assert run_cli(spec, tmp_path / "one", cache) == 0
    assert run_cli(spec, tmp_path / "two", cache) == 0


def test_editing_the_spec_replaces_the_pending_ask(tmp_path, work):
    run_dir, cache = work
    ep = episode("ep", [event("p1", 2, PAT, thread="t-p")])
    path = write_jsonl(tmp_path / "eps.jsonl", [ep])
    spec = write_spec(tmp_path / "spec.yaml", findings_spec(path))
    run_cli(spec, run_dir, cache)
    (old,) = pending_files(run_dir)

    label = {**findings_spec(path)["label"], "prompt": "A stricter prompt.\n\n{episode}"}
    write_spec(spec, findings_spec(path, label=label))
    assert run_cli(spec, run_dir, cache) == 75
    (new,) = pending_files(run_dir)
    assert new["key"] != old["key"]


def test_verdict_workflow_completes_in_one_pass_and_pins_the_earliest_matching_review(tmp_path, work):
    run_dir, cache = work
    first = episode(
        "ep7",
        [
            event("r0", 5, PAT, kind="review", unit=None, subject="s0", state="COMMENTED"),
            event("r1", 12, OLIVIA, kind="review", unit=None, subject="s1", state="APPROVED"),
            event("r2", 15, PAT, kind="review", unit=None, subject="s1", state="CHANGES_REQUESTED"),
            event("r3", 25, QUINN, kind="review", unit=None, subject="s2", state="APPROVED"),
        ],
        attrs={"number": 7},
    )
    second = episode("ep7b", [event("r4", 25, QUINN, kind="review", unit=None, subject="s2", state="APPROVED")])
    spec = write_spec(tmp_path / "spec.yaml", verdict_spec(write_jsonl(tmp_path / "eps.jsonl", [first, second])))

    assert run_cli(spec, run_dir, cache) == 0
    assert pending_files(run_dir) == []
    rows = ledger(run_dir)
    assert [(r["status"], r["case_id"]) for r in rows] == [("admitted", "ep7--s1"), ("admitted", "ep7b--s2")]
    assert [[c["value"] for c in r["claims"]] for r in rows] == [["request_changes"], ["approve"]]
    assert [c["kind"] for c in rows[0]["claims"]] == ["verdict"]


def test_controls_are_chosen_by_hash_order_capped_and_never_come_from_dropped_evidence(tmp_path, work):
    run_dir, cache = work

    def approved(name, **kw):
        extra = kw.pop("extra", [])
        return episode(
            name,
            [event(f"a-{name}", 50, kw.pop("reviewer", PAT), kind="review", unit=None, subject="s2", state="APPROVED"), *extra],
            **kw,
        )

    eps = [
        approved("c1"),
        approved("c2"),
        approved("c3"),
        approved("c4"),
        approved("c5", extra=[event("x5", 51, QUINN, kind="review", unit=None, subject="s2", state="CHANGES_REQUESTED")]),
        approved("c6", terminal="closed"),
        episode("c7", [event("a-c7", 50, PAT, kind="review", unit=None, subject="s2", state="COMMENTED")]),
        approved("c8", extra=[event("b8", 12, BOT, thread="t-bot", subject="s2")]),
        approved("c9", reviewer=OLIVIA),
    ]
    controls = {
        "max": 2,
        "terminal": ["merged"],
        "require": {"kinds": ["review"], "actors": ["person"], "exclude_owner": True, "attrs": {"state": ["APPROVED"]}},
        "forbid": {"kinds": ["review"], "attrs": {"state": ["CHANGES_REQUESTED"]}},
    }
    cut = {"strategy": "best_round", "controls": controls}
    path = write_jsonl(tmp_path / "eps.jsonl", eps)
    spec = write_spec(tmp_path / "spec.yaml", findings_spec(path, cut=cut))

    assert run_cli(spec, run_dir, cache) == 0
    by_episode = {r["episode_id"]: r for r in ledger(run_dir)}
    assert [e for e, r in by_episode.items() if r["status"] == "control"] == ["c3", "c4"]
    assert by_episode["c4"]["case_id"] == "c4--s2"
    assert by_episode["c4"]["claims"] == []
    assert {e: by_episode[e]["reason"] for e in ("c1", "c2")} == {
        "c1": "control candidate not selected",
        "c2": "control candidate not selected",
    }
    assert {e: (by_episode[e]["status"], by_episode[e]["reason"]) for e in ("c5", "c6", "c7", "c9")} == {
        e: ("skipped", "no evidence") for e in ("c5", "c6", "c7", "c9")
    }
    assert (by_episode["c8"]["status"], by_episode["c8"]["reason"]) == ("skipped", "all drafts dropped")
    written = json.loads((run_dir / "out" / "cases.json").read_text())
    assert [(c["id"], c["control"], c["claims"]) for c in written["cases"]] == [("c3--s2", True, []), ("c4--s2", True, [])]

    write_jsonl(tmp_path / "eps.jsonl", list(reversed(eps)))
    assert run_cli(spec, tmp_path / "second", cache) == 0
    assert sorted(r["episode_id"] for r in ledger(tmp_path / "second") if r["status"] == "control") == ["c3", "c4"]


APPROVAL_CONTROLS = {
    "max": 2,
    "terminal": ["merged"],
    "require": {"kinds": ["review"], "actors": ["person"], "exclude_owner": True, "attrs": {"state": ["APPROVED"]}},
}


def test_a_control_pins_the_state_that_was_approved_not_a_later_one(tmp_path, work):
    run_dir, cache = work
    eps = [
        episode("early", [event("a1", 5, PAT, kind="review", unit=None, subject="s0", state="APPROVED")]),
        episode(
            "twice",
            [
                event("a2", 5, PAT, kind="review", unit=None, subject="s0", state="APPROVED"),
                event("a3", 15, QUINN, kind="review", unit=None, subject="s1", state="APPROVED"),
            ],
        ),
        episode("unknown", [event("a4", 5, PAT, kind="review", unit=None, subject=None, state="APPROVED")]),
    ]
    cut = {"strategy": "best_round", "controls": {**APPROVAL_CONTROLS, "max": 5}}
    spec = write_spec(tmp_path / "spec.yaml", findings_spec(write_jsonl(tmp_path / "eps.jsonl", eps), cut=cut))

    assert run_cli(spec, run_dir, cache) == 0
    assert {r["episode_id"]: (r["status"], r["case_id"]) for r in ledger(run_dir)} == {
        "early": ("control", "early--s0"),
        "twice": ("control", "twice--s1"),
        "unknown": ("skipped", None),
    }


def test_a_control_that_is_too_big_is_rejected_by_the_size_gate(tmp_path, work):
    run_dir, cache = work
    ep = episode("big", [event("a1", 50, PAT, kind="review", unit=None, subject="s2", state="APPROVED")])
    cut = {"strategy": "best_round", "controls": APPROVAL_CONTROLS}
    spec = write_spec(
        tmp_path / "spec.yaml",
        findings_spec(write_jsonl(tmp_path / "eps.jsonl", [ep]), cut=cut, gates=[{"gate": "size", "max_chars": 5}]),
    )

    assert run_cli(spec, run_dir, cache) == 3
    (row,) = ledger(run_dir)
    assert (row["status"], row["reason"]) == ("rejected", "size: 34 chars, limit 5")


def test_a_failed_model_ask_beside_admitted_cases_exits_4_and_still_writes_the_set(tmp_path, work, capsys):
    run_dir, cache = work
    eps = [
        episode("clean", [event("a1", 50, PAT, kind="review", unit=None, subject="s2", state="APPROVED")]),
        episode("ep", [event("p1", 2, PAT, thread="t-p")]),
    ]
    cut = {"strategy": "best_round", "controls": APPROVAL_CONTROLS}
    spec = write_spec(tmp_path / "spec.yaml", findings_spec(write_jsonl(tmp_path / "eps.jsonl", eps), cut=cut))

    assert run_cli(spec, run_dir, cache, *exec_args("bad")) == 4
    assert {r["episode_id"]: r["status"] for r in ledger(run_dir)} == {"clean": "control", "ep": "rejected"}
    assert "1 model asks got no acceptable answer" in capsys.readouterr().err
    assert [c["id"] for c in json.loads((run_dir / "out" / "cases.json").read_text())["cases"]] == ["clean--s2"]


def test_exec_backend_runs_both_waves_in_one_invocation(tmp_path, work):
    run_dir, cache = work
    ep = episode("ep", [event("p1", 2, PAT, thread="t-p")])
    gates = [{"gate": "no_leak"}, {"gate": "verify", "prompt": "Check each claim.\n\n{case}"}]
    spec = write_spec(tmp_path / "spec.yaml", findings_spec(write_jsonl(tmp_path / "eps.jsonl", [ep]), gates=gates))

    assert run_cli(spec, run_dir, cache, *exec_args("good")) == 0
    (row,) = ledger(run_dir)
    assert (row["status"], row["case_id"], len(row["claims"])) == ("admitted", "ep--s0", 1)
    assert pending_files(run_dir) == []
    assert (run_dir / "out" / "cases.json").exists()


def test_exec_backend_passes_the_previous_error_and_gives_up_after_three_replies(tmp_path, work):
    run_dir, cache = work
    ep = episode("ep", [event("p1", 2, PAT, thread="t-p")])
    spec = write_spec(tmp_path / "spec.yaml", findings_spec(write_jsonl(tmp_path / "eps.jsonl", [ep])))

    assert run_cli(spec, run_dir, cache, *exec_args("flaky")) == 0
    assert [r["status"] for r in ledger(run_dir)] == ["admitted"]

    failing_dir = tmp_path / "failing"
    assert run_cli(spec, failing_dir, tmp_path / "other-cache", *exec_args("bad")) == 3
    (row,) = ledger(failing_dir)
    assert row["status"] == "rejected"
    assert row["reason"].startswith("label failed: reply: Invalid JSON")
    assert sorted(p.name[-6:] for p in (failing_dir / "llm" / "rejected").iterdir()) == ["1.json", "2.json", "3.json"]
    assert not (failing_dir / "out").exists()


def test_verify_asks_are_a_second_wave_and_unsupported_claims_are_removed(tmp_path, work):
    run_dir, cache = work
    eps = [episode(name, [event(f"p-{name}", 2, PAT, thread=f"t-{name}")]) for name in ("ep-a", "ep-b")]
    gates = [{"gate": "verify", "prompt": "Check each claim.\n\n{case}"}]
    spec = write_spec(tmp_path / "spec.yaml", findings_spec(write_jsonl(tmp_path / "eps.jsonl", eps), gates=gates))

    assert run_cli(spec, run_dir, cache) == 75
    assert {p["purpose"] for p in pending_files(run_dir)} == {"label"}
    for p in pending_files(run_dir):
        answer(p, good_reply(draft_ids(p)))

    assert run_cli(spec, run_dir, cache) == 75
    verifying = [p for p in pending_files(run_dir) if p["purpose"] == "verify"]
    assert len(verifying) == 2
    assert not (run_dir / "out").exists()
    assert sorted(r["status"] for r in ledger(run_dir)) == ["pending", "pending"]
    for p in verifying:
        supported = "t-ep-a" in p["prompt"]
        (claim,) = claim_ids(p)
        reason = "the thread shows it" if supported else "adds a detail the thread never gave"
        answer(p, {"checks": [{"claim": claim, "supported": supported, "reason": reason}]})

    assert run_cli(spec, run_dir, cache) == 0
    rows = {r["episode_id"]: r for r in ledger(run_dir)}
    assert (rows["ep-a"]["status"], len(rows["ep-a"]["claims"])) == ("admitted", 1)
    assert (rows["ep-b"]["status"], rows["ep-b"]["reason"]) == ("rejected", "verify: no claim supported")
    assert rows["ep-b"]["dropped"] == [{"draft": "t-ep-b", "reason": "unsupported: adds a detail the thread never gave"}]
    assert [c["id"] for c in json.loads((run_dir / "out" / "cases.json").read_text())["cases"]] == ["ep-a--s0"]


def test_the_size_gate_rejects_a_case_that_is_too_big(tmp_path, work):
    run_dir, cache = work
    ep = episode("ep", [event("p1", 2, PAT, thread="t-p")])
    spec = write_spec(
        tmp_path / "spec.yaml",
        findings_spec(write_jsonl(tmp_path / "eps.jsonl", [ep]), gates=[{"gate": "size", "max_chars": 5}]),
    )
    run_cli(spec, run_dir, cache)
    answer(pending_files(run_dir)[0], good_reply(["t-p"]))
    assert run_cli(spec, run_dir, cache) == 3
    (row,) = ledger(run_dir)
    assert (row["status"], row["reason"]) == ("rejected", "size: 11 chars, limit 5")


def test_the_episode_list_is_frozen_and_limit_takes_a_prefix(tmp_path, work):
    run_dir, cache = work
    eps = [episode(name, [event(f"p-{name}", 2, PAT, thread=f"t-{name}")]) for name in ("ep-a", "ep-b", "ep-c")]
    path = write_jsonl(tmp_path / "eps.jsonl", eps[:2])
    spec = write_spec(tmp_path / "spec.yaml", findings_spec(path))

    run_cli(spec, run_dir, cache, "--limit", "1")
    assert [r["episode_id"] for r in ledger(run_dir)] == ["ep-a"]
    assert json.loads((run_dir / "episodes.json").read_text())["ids"] == ["ep-a", "ep-b"]

    write_jsonl(path, eps)
    run_cli(spec, run_dir, cache)
    assert [r["episode_id"] for r in ledger(run_dir)] == ["ep-a", "ep-b"]


def test_a_run_dir_frozen_for_another_source_is_refused(tmp_path, work, capsys):
    run_dir, cache = work
    one = write_spec(tmp_path / "one.yaml", findings_spec(write_jsonl(tmp_path / "one.jsonl", [episode("ep", [])])))
    two = write_spec(tmp_path / "two.yaml", findings_spec(write_jsonl(tmp_path / "two.jsonl", [episode("ep", [])])))
    run_cli(one, run_dir, cache)
    assert run_cli(two, run_dir, cache) == 2
    assert "frozen for a different source" in capsys.readouterr().err


def test_usage_errors_exit_2(tmp_path, work, capsys):
    run_dir, cache = work
    ep = episode("ep", [event("p1", 2, PAT, thread="t-p")])
    spec = write_spec(tmp_path / "spec.yaml", findings_spec(write_jsonl(tmp_path / "eps.jsonl", [ep])))
    assert run_cli(spec, run_dir, cache, "--llm", "exec") == 2
    assert "--llm exec needs --llm-cmd" in capsys.readouterr().err
    broken = tmp_path / "broken.yaml"
    broken.write_text("name: nothing else\n")
    assert run_cli(broken, run_dir, cache) == 2
    with pytest.raises(SystemExit) as parse_error:
        main(["run"])
    assert parse_error.value.code == 2


def test_actor_census_lists_every_actor_with_event_and_draft_counts(tmp_path, work):
    run_dir, cache = work
    ep = episode(
        "ep",
        [
            event("p1", 2, PAT, thread="t-p"),
            event("p1b", 3, PAT, "agreed", thread="t-p"),
            event("o1", 4, OLIVIA, "done", thread="t-p"),
            event("c1", 5, Actor(id="ci-runner", kind="person"), "plan ok", kind="issue_comment", unit=None),
        ],
    )
    spec = write_spec(tmp_path / "spec.yaml", findings_spec(write_jsonl(tmp_path / "eps.jsonl", [ep])))
    run_cli(spec, run_dir, cache)
    census = json.loads((run_dir / "report.json").read_text())["census"]
    assert census == [
        {"actor": "pat", "kind": "person", "events": 2, "drafts": 1, "spec": ""},
        {"actor": "ci-runner", "kind": "person", "events": 1, "drafts": 0, "spec": "system"},
        {"actor": "olivia", "kind": "person", "events": 1, "drafts": 0, "spec": ""},
    ]
    assert "| pat | person | - | 2 | 1 |" in (run_dir / "report.md").read_text()


def test_timeline_jsonl_discovers_closed_episodes_and_accumulates_material(tmp_path):
    open_episode = episode("open", [], terminal=None, closed=None)
    closed = episode("closed", [])
    source = TimelineJsonl({"path": str(write_jsonl(tmp_path / "eps.jsonl", [closed, open_episode]))}, tmp_path)

    assert source.discover() == ["closed"]
    loaded = source.load("closed")
    assert source.pin(loaded, loaded.state("s1")) == {"episode_id": "closed", "state_id": "s1"}
    assert source.material(loaded, loaded.state("s2"), []) == {"main.tf": "resource a\nresource a2\n", "other.tf": "resource b\n"}
    assert source.material(loaded, loaded.state("s1"), ["main.tf", "gone.tf"]) == {"main.tf": "resource a\n", "gone.tf": ""}
    with pytest.raises(SpecError):
        TimelineJsonl({}, tmp_path)


def test_a_label_prompt_without_the_episode_placeholder_is_a_spec_error(tmp_path, work, capsys):
    run_dir, cache = work
    path = write_jsonl(tmp_path / "eps.jsonl", [episode("ep", [])])
    label = {**findings_spec(path)["label"], "prompt": "Restate findings."}
    spec = write_spec(tmp_path / "spec.yaml", findings_spec(path, label=label))
    assert run_cli(spec, run_dir, cache) == 2
    assert "label.prompt needs an {episode} placeholder" in capsys.readouterr().err
