"""One test per defect the two backend reviews found. Each one failed before its fix."""

import ast
import json
import shutil
import socket
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import pytest

from evalminer.workbench import core, server, session
from evalminer.workbench.model import Change, Entry, Judgement, Outcome, Refused, Rule, Term
from evalminer.workbench.pool import build_pool
from evalminer.workbench.session import open_workbench
from tests.workbench.synth import build_findings_run

KEY = "claim:synth--1004/f-b30ed328ce65"
CASE = "case:synth--1004--e4s0"


@pytest.fixture
def pool(findings_run, run_cache):
    return build_pool(findings_run, run_cache)


def commit(pool, state, **change):
    change = Change(id=f"c{state.seq}", base=state.seq, **change)
    entry = Entry(seq=state.seq + 1, at=datetime(2026, 1, 1, tzinfo=UTC), reviewer="Dana",
                  on_version=state.version, lane="direct", change=change, prev="")
    return core.step(lambda _: pool, state, entry)


def out_rule(name, kind, facet, *values):
    return Rule(id=name, kind=kind, effect="out", when=(Term(facet=facet, values=values),))


def test_ruling_a_rejected_example_in_waits_for_the_miner(pool):
    rejected = next(k for k, i in pool.items.items() if i.kind == "case" and i.mined == "out")
    start = core.genesis(pool)
    state = commit(pool, start, judgements=[Judgement(item=rejected, decision="in", text="a real miss")])
    assert core.decide(pool, state, rejected) == Outcome(decision="in", by="judgement", waiting=True)
    assert [(r.item, r.text) for r in core.handoff(pool, state).rulings] == [(rejected, "a real miss")]
    health = core.health(pool, state)
    assert health.waiting == 1 and health.cases_in == core.health(pool, start).cases_in == 23
    assert state.version == 0


def test_a_kept_claim_keeps_its_example_when_a_rule_would_drop_it(pool):
    rule = out_rule("ones", "case", "claims on case", "1")
    start = core.genesis(pool)
    kept = commit(pool, start, judgements=[Judgement(item=KEY, decision="in")])
    with pytest.raises(Refused) as error:
        commit(pool, kept, add_rules=[rule])
    assert error.value.refusal.reason == "born_contested" and error.value.refusal.items == (KEY,)

    ruled = commit(pool, start, add_rules=[rule])
    assert core.decide(pool, ruled, CASE) == Outcome(decision="out", by="rule:ones")
    back = commit(pool, ruled, judgements=[Judgement(item=KEY, decision="in")])
    assert core.decide(pool, back, CASE) == Outcome(decision="in", by="mined")
    assert back.contested == ("ones",)
    assert [e.row.key for e in core.policy(pool, back).rules[0].exceptions] == [KEY]
    shipped = sum(len(a.claims) for a in core.admitted(pool, back))
    assert shipped == core.health(pool, back).claims_in == core.health(pool, ruled).claims_in + 1
    ways = core.policy(pool, back).contests[0].ways_out
    assert [w.say for w in ways] == ["Revise 1 earlier judgement to agree with this rule", "Retire this rule"]
    revised = commit(pool, back, judgements=ways[0].change.judgements)
    assert not revised.contested and core.decide(pool, revised, CASE) == Outcome(decision="out", by="rule:ones")


def test_a_kept_claim_on_a_left_out_example_does_not_ship(pool):
    def part(state):
        return next(p for p in core.card(pool, state, KEY).parts if p.key == KEY)

    start = core.genesis(pool)
    assert pool.items[KEY].holders == (CASE,) and part(start).ships
    state = commit(pool, start, judgements=[Judgement(item=CASE, decision="out")])
    assert part(state).outcome.decision == "in" and not part(state).ships
    row = next(r for r in core.browse(pool, state, kind="claim", limit=500).rows if r.key == KEY)
    assert row.outcome.decision == "in" and not row.ships


def test_a_control_that_cannot_be_loaded_blocks_export(pool):
    control = next(i for i in pool.items.values() if i.kind == "case" and i.case and i.case.is_control)
    broken = control.model_copy(update={"case": None, "can_include": False,
                                        "view": control.view.model_copy(update={"input": None})})
    pool = pool.model_copy(update={"items": {**pool.items, control.key: broken}})
    state = core.genesis(pool)
    assert core.decide(pool, state, control.key) == Outcome(decision="in", by="mined")
    with pytest.raises(Refused, match="Restore the missing offline case"):
        commit(pool, state, export=True)


def test_prose_is_never_a_choice_and_a_rule_cannot_name_one_item(tmp_path, pool):
    small = build_findings_run(tmp_path / "small", episodes=14)
    tiny = build_pool(small, small.parent / "cache")
    assert sum(i.kind == "claim" for i in tiny.items.values()) <= 12
    assert {f.name: f.values for f in tiny.facets["claim"] if f.editable} == tiny.spec.label.choices()
    prose = {"title", "statement", "quote"}
    assert not prose & {f.name for f in tiny.facets["claim"]} and not prose & tiny.items[KEY].facets.keys()
    with pytest.raises(Refused) as error:
        commit(pool, core.genesis(pool), add_rules=[out_rule("one", "claim", "mentions", "1004")])
    assert error.value.refusal.say == "This rule matches one item. Judge that item instead."
    assert error.value.refusal.items == (KEY,)


def test_an_edit_to_the_same_value_is_no_change(pool):
    start = core.genesis(pool)
    same = Rule(id="same", kind="claim", effect="edit", edits={"severity": "high"},
                when=(Term(facet="severity", values=("high",)),))
    with pytest.raises(Refused) as error:
        commit(pool, start, add_rules=[same])
    assert error.value.refusal.reason == "no_effect"
    state = commit(pool, start, judgements=[Judgement(item=KEY, decision="in", edits={"severity": "high"})])
    assert core.decide(pool, state, KEY) == Outcome(decision="in", by="judgement")
    assert state.version == 0 and state.digest == start.digest
    assert core.suggest(pool, state, [KEY]) == []


def test_a_preview_names_the_judgement_that_will_dispute_a_rule(pool):
    rule = out_rule("people", "claim", "raised by", "person")
    state = commit(pool, core.genesis(pool), judgements=[Judgement(item=KEY, decision="out")])
    state = commit(pool, state, add_rules=[rule])
    revise = Change(id="revise", base=state.seq, judgements=[Judgement(item=KEY, decision="in", revises=1, text="real")])
    diff = core.preview(lambda _: pool, state, revise)
    assert not diff.refused and [(e.row.key, e.judged.text) for e in diff.exceptions] == [(KEY, "real")]
    disputed = commit(pool, state, judgements=revise.judgements)
    assert disputed.contested == ("people",)
    revision = next(w for w in core.policy(pool, disputed).contests[0].ways_out if w.say.startswith("Revise"))
    assert not revision.exceptions
    assert revision.change.judgements[0].text == "Revised to agree with the rule. Earlier note: real"


def test_leaving_an_item_out_does_not_dispute_an_edit_rule(pool):
    rule = Rule(id="soften", kind="claim", effect="edit", edits={"severity": "low"},
                when=(Term(facet="category", values=("correctness",)),))
    state = commit(pool, core.genesis(pool), add_rules=[rule])
    state = commit(pool, state, judgements=[Judgement(item=KEY, decision="out", text="duplicate")])
    assert state.contested == () and core.policy(pool, state).rules[0].exceptions == ()
    assert commit(pool, state, export=True).version == state.version


def test_a_reused_change_id_with_another_body_is_refused(findings_run, run_cache):
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        first = wb.commit(Change(id="one", base=0, judgements=[Judgement(item=KEY, decision="out", text="a")]))
        rung = first.suggestions[0].change
        applied = wb.commit(rung)
        wb.commit(Change(id="retire", base=2, retire_rules=[rung.add_rules[0].id]))
        assert wb.commit(rung) == applied
        with pytest.raises(Refused) as error:
            wb.commit(rung.model_copy(update={"base": 3}))
        assert error.value.refusal.reason == "stale" and wb.seq == 3
    finally:
        wb.close()


def test_several_judgements_in_one_change_do_not_repeat_a_suggestion(findings_run, run_cache):
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        keys = [k for k, i in wb._pool.items.items() if i.facets.get("raiser") == "pat"][:3]
        calls = [Judgement(item=k, decision="out", text=f"note {n}", reasons=[Term(facet="raiser", values=["pat"])])
                 for n, k in enumerate(keys)]
        says = [p.say for p in wb.commit(Change(id="three", base=0, judgements=calls)).suggestions]
        assert says and len(says) == len(set(says))
    finally:
        wb.close()


def test_a_spot_card_served_in_a_longer_batch_still_counts(findings_run, run_cache):
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        five = {c.key for c in wb.batch(5).cards}
        extra = next(c for c in wb.batch(8).cards if c.key not in five and c.lane == "spot")
        calls = [Judgement(item=p.key, decision="in") for p in extra.parts if p.kind != "draft"]
        assert wb.commit(Change(id="spot", base=0, judgements=calls)).health.spot.n == 1
    finally:
        wb.close()


def test_a_repaired_cache_repairs_the_import(findings_run, run_cache):
    hidden = findings_run.parent / "episodes.hidden"
    (findings_run.parent / "episodes.jsonl").rename(hidden)
    wb = open_workbench(findings_run, "Dana", run_cache)
    assert wb.state().problems and wb.card(CASE).input is None
    wb.close()
    hidden.rename(findings_run.parent / "episodes.jsonl")
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        assert not wb.state().problems and wb.card(CASE).input
    finally:
        wb.close()


def test_missing_export_files_come_back_at_start(findings_run, run_cache):
    wb = open_workbench(findings_run, "Dana", run_cache)
    made = wb.commit(Change(id="export", base=0, export=True)).export
    wb.close()
    shutil.rmtree(made.dir)
    (findings_run / "workbench/handoff/HANDOFF.md").unlink()
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        assert sorted(p.name for p in Path(made.dir).iterdir()) == sorted(made.files)
        assert (findings_run / "workbench/handoff/HANDOFF.md").exists() and not wb.state().problems
    finally:
        wb.close()


def test_a_rebase_sends_a_rewritten_judged_claim_to_audit(pool):
    state = commit(pool, core.genesis(pool), judgements=[Judgement(item=KEY, decision="in")])
    item = pool.items[KEY]
    rewritten = item.model_copy(update={"claim": item.claim.model_copy(update={"title": "A different claim"})})
    newer = pool.model_copy(update={"fingerprint": "f" * 64, "items": {**pool.items, KEY: rewritten}})
    change = Change(id="rebase", base=1, rebase=newer.fingerprint)
    entry = Entry(seq=2, at=datetime(2026, 1, 1, tzinfo=UTC), reviewer="Dana", on_version=state.version,
                  lane="direct", change=change, prev="")
    after = core.step({pool.fingerprint: pool, newer.fingerprint: newer}.__getitem__, state, entry)
    assert KEY in after.audit
    first = core.next_batch(newer, after).cards[0]
    assert (first.lane, first.why) == ("audit", "Check the new mining result.") and first.key == CASE


@pytest.fixture
def live(findings_run, run_cache):
    wb = open_workbench(findings_run, "Dana", run_cache)
    httpd = server.make_server(wb, 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd.server_port
    httpd.shutdown()
    httpd.server_close()
    thread.join(5)
    wb.close()


def fetch(port, path, method="GET", body=None):
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method, data=body,
                                     headers={"Content-Type": "application/json"} if body is not None else {})
    try:
        with urllib.request.urlopen(request, timeout=3) as reply:
            return reply.status, json.loads(reply.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def test_an_idle_connection_does_not_hold_up_the_page(live):
    with socket.create_connection(("127.0.0.1", live)):
        status, state = fetch(live, "/api/state")
    assert status == 200 and state["health"]["cases_in"] == 23


def test_every_failure_over_the_socket_is_the_json_envelope(live):
    assert fetch(live, "/api/state", method="PUT", body=b"{}") == (405, {"say": "Use GET or POST."})
    assert fetch(live, "/api/state", method="DELETE") == (405, {"say": "Use GET or POST."})
    assert fetch(live, "/api/nope") == (404, {"say": "Route not found."})
    status, reply = fetch(live, "/api/commit", method="POST", body=b'{"id": "x", "base": 0}')
    assert status == 409 and reply["reason"] == "no_effect"


def test_the_page_layer_reaches_the_dataset_only_through_the_session():
    root = Path(server.__file__).parent
    names = {node.module for node in ast.walk(ast.parse((root / "server.py").read_text()))
             if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("evalminer")}
    assert names == {"evalminer.workbench.model", "evalminer.workbench.session"}


def rebase(pools, state, target):
    change = Change(id=f"rebase{state.seq}", base=state.seq, rebase=target.fingerprint)
    entry = Entry(seq=state.seq + 1, at=datetime(2026, 1, 1, tzinfo=UTC), reviewer="Dana", on_version=state.version,
                  lane="direct", change=change, prev="")
    return core.step({p.fingerprint: p for p in pools}.__getitem__, state, entry)


def test_a_review_keeps_the_snapshot_it_was_written_against(findings_run, run_cache):
    hidden = findings_run.parent / "episodes.hidden"
    (findings_run.parent / "episodes.jsonl").rename(hidden)
    wb = open_workbench(findings_run, "Dana", run_cache)
    wb.commit(Change(id="one", base=0, judgements=[Judgement(item=KEY, decision="out")]))
    before = wb.state()
    assert wb.card(CASE).parts[0].outcome == Outcome(decision="out", by="empty") and before.health.cases_in == 22
    wb.close()
    hidden.rename(findings_run.parent / "episodes.jsonl")
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        after = wb.state()
        assert after.problems and wb.card(CASE).input is None
        assert (after.seq, after.version, after.health) == (before.seq, before.version, before.health)
    finally:
        wb.close()


def test_an_export_folder_that_does_not_match_the_log_is_written_again(findings_run, run_cache):
    wb = open_workbench(findings_run, "Dana", run_cache)
    made = wb.commit(Change(id="export", base=0, export=True)).export
    wb.close()
    name = sorted(made.files)[0]
    Path(made.files[name]).write_text("from another dataset")
    record = Path(made.dir + ".json")
    record.write_text(json.dumps({"digest": "another"}))
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        assert Path(made.files[name]).read_text() != "from another dataset"
        assert json.loads(record.read_text())["digest"] == wb.digest and not wb.state().problems
    finally:
        wb.close()


def test_a_carried_rule_still_decides_after_a_smaller_re_mine(tmp_path, pool):
    small = build_findings_run(tmp_path / "small", episodes=8)
    newer = build_pool(small, small.parent / "cache")
    assert newer.items[KEY].facets["severity"] == pool.items[KEY].facets["severity"] == "high"
    state = commit(pool, core.genesis(pool), add_rules=[out_rule("high", "claim", "severity", "high")])
    assert core.decide(pool, state, KEY) == Outcome(decision="out", by="rule:high")
    after = rebase([pool, newer], state, newer)
    assert core.decide(newer, after, KEY) == Outcome(decision="out", by="rule:high")


def test_a_same_value_edit_is_stored_as_no_edit(pool):
    same = {"severity": pool.items[KEY].facets["severity"]}
    state = commit(pool, core.genesis(pool), judgements=[Judgement(item=KEY, decision="in", edits=same)])
    assert state.judgements[KEY][0].edits == {} and core.health(pool, state).special_cases == 0


def test_a_preview_answers_a_used_change_id_the_way_commit_does(findings_run, run_cache):
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        change = Change(id="one", base=0, judgements=[Judgement(item=KEY, decision="out")])
        receipt = wb.commit(change)
        assert wb.preview(change) == receipt.diff
        assert wb.preview(change.model_copy(update={"base": 1})).refused.reason == "stale"
    finally:
        wb.close()


class Rejects:
    def write(self, cases, out, info):
        raise ValueError("no pin")


def test_an_export_the_exporter_rejects_saves_nothing_and_never_blocks_a_start(findings_run, run_cache, monkeypatch):
    wb = open_workbench(findings_run, "Dana", run_cache)
    with monkeypatch.context() as patch:
        patch.setattr(session, "make_exporter", lambda ref: Rejects())
        with pytest.raises(ValueError, match="no pin"):
            wb.commit(Change(id="rejected", base=0, export=True))
    assert wb.seq == 0 and not (findings_run / "workbench/log.jsonl").exists()
    made = wb.commit(Change(id="export", base=0, export=True)).export
    wb.close()
    shutil.rmtree(made.dir)
    monkeypatch.setattr(session, "make_exporter", lambda ref: Rejects())
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        assert wb.state().problems == ("Export v0 could not be written again: no pin",) and wb.seq == 1
    finally:
        wb.close()


def test_a_change_that_cannot_reach_the_log_is_reported_as_not_saved(findings_run, run_cache):
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        (findings_run / "workbench/log.jsonl").mkdir()
        body = Change(id="one", base=0, judgements=[Judgement(item=KEY, decision="out")]).model_dump_json().encode()
        status, _, reply = server.handle(wb, "POST", "/api/commit", {}, body)
        assert status == 500 and json.loads(reply)["say"].startswith("The change was not saved") and wb.seq == 0
        assert server.handle(wb, "POST", "/api/commit", {}, body)[0] == 503
    finally:
        wb.close()


def test_a_case_rule_refused_over_a_kept_claim_offers_a_way_out(pool):
    kept = commit(pool, core.genesis(pool), judgements=[Judgement(item=KEY, decision="in")])
    with pytest.raises(Refused) as error:
        commit(pool, kept, add_rules=[out_rule("ones", "case", "claims on case", "1")])
    ways = error.value.refusal.ways_out
    assert [w.say for w in ways] == ["Revise 1 earlier judgement to agree with this rule"]
    assert [r.row.key for r in ways[0].revises] == [KEY]


def test_open_audit_work_survives_a_second_re_mine(pool):
    state = commit(pool, core.genesis(pool), judgements=[Judgement(item=KEY, decision="in")])
    item = pool.items[KEY]
    rewritten = item.model_copy(update={"claim": item.claim.model_copy(update={"title": "A different claim"})})
    newer = pool.model_copy(update={"fingerprint": "f" * 64, "items": {**pool.items, KEY: rewritten}})
    newest = newer.model_copy(update={"fingerprint": "e" * 64})
    once = rebase([pool, newer, newest], state, newer)
    twice = rebase([pool, newer, newest], once, newest)
    assert KEY in once.audit and KEY in twice.audit
    assert core.next_batch(newest, twice).cards[0].lane == "audit"


def test_a_revision_of_a_finished_spot_card_is_not_a_new_spot_check(findings_run, run_cache):
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        spot = next(c for c in wb.batch(8).cards if c.lane == "spot")
        calls = [Judgement(item=p.key, decision="in") for p in spot.parts if p.kind != "draft"]
        wb.commit(Change(id="a", base=0, judgements=calls))
        wb.commit(Change(id="b", base=1, judgements=[Judgement(item=calls[-1].item, decision="out", revises=1)]))
        log = (findings_run / "workbench/log.jsonl").read_text().splitlines()
        assert [json.loads(line)["lane"] for line in log] == ["spot", "direct"]
    finally:
        wb.close()


def test_a_refused_preview_names_the_judgement_the_change_itself_adds(pool):
    change = Change(id="both", base=0, judgements=[Judgement(item=KEY, decision="in")],
                    add_rules=[out_rule("people", "claim", "backing", "person")])
    diff = core.preview(lambda _: pool, core.genesis(pool), change)
    assert diff.refused.reason == "born_contested" and [e.row.key for e in diff.exceptions] == [KEY]


def test_head_and_a_request_cut_short_get_an_error_not_a_write(live):
    with pytest.raises(urllib.error.HTTPError) as error:
        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{live}/api/state", method="HEAD"), timeout=3)
    assert error.value.code == 405
    body = Change(id="short", base=0, judgements=[Judgement(item=KEY, decision="out")]).model_dump_json().encode()
    head = f"POST /api/commit HTTP/1.1\r\nHost: 127.0.0.1:{live}\r\nContent-Type: application/json\r\n"
    with socket.create_connection(("127.0.0.1", live)) as conn:
        conn.sendall(head.encode() + f"Content-Length: {len(body) + 40}\r\n\r\n".encode() + body)
        conn.shutdown(socket.SHUT_WR)
        reply = conn.recv(65536)
    assert reply.split(b"\r\n")[0].endswith(b"400 Bad Request")
    assert fetch(live, "/api/state")[1]["seq"] == 0
