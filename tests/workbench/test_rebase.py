import json

from evalminer.workbench.model import Change, Judgement, Rule, Term
from evalminer.workbench.pool import fingerprint
from evalminer.workbench.session import open_workbench


def test_rebase_carries_orphans_and_resolves_waiting_draft(findings_run, run_cache):
    run = findings_run
    ledger = run / "ledger.jsonl"
    original = ledger.read_bytes()
    rows = [json.loads(line) for line in original.splitlines()]
    holder = next(r for r in rows if r["status"] == "admitted" and r["dropped"] and r["episode_id"] != "synth--1004")
    draft_id = holder["dropped"][0]["draft"]
    draft = f"draft:{holder['episode_id']}/{draft_id}"
    key = "claim:synth--1004/f-b30ed328ce65"
    wb = open_workbench(run, "Dana", run_cache)
    try:
        first = Change(id="first", base=0, judgements=[
            Judgement(item=key, decision="out", text="do not forget me"),
            Judgement(item=draft, decision="in", text="please label this"),
        ])
        receipt = wb.commit(first)
        assert receipt.version == 1
        assert wb.handoff().rulings[0].item == draft
        old_rows = wb.browse(kind="claim")
    finally:
        wb.close()

    new_claim = dict(holder["claims"][0], id="new", cites=[draft_id])
    holder["claims"].append(new_claim)
    new_key = f"claim:{holder['episode_id']}/new"
    ledger.write_text("".join(json.dumps(r) + "\n" for r in rows if r["episode_id"] != "synth--1004"))
    wb = open_workbench(run, "Quinn", run_cache)
    try:
        proposal = wb.state().rebase
        assert proposal.rebase == fingerprint(run)
        assert {r.key for r in proposal.orphans} == {key, draft}
        assert [r.key for r in proposal.rulings_met] == [draft]
        assert wb.seq == wb.version == 1
        assert wb.preview(Change(id="bad", base=1, rebase="../unknown")).refused.reason == "invalid"
        change = Change(id="rebase", base=1, rebase=proposal.rebase)
        assert wb.preview(change) == proposal
        after = wb.commit(change)
        assert after.version == 2 and after.diff == proposal == wb.diff(1, 2)
        assert wb.state().rebase is None and not wb.handoff().rulings
        assert wb.browse(kind="claim", version=1) == old_rows
        assert wb.batch().cards[0].lane == "audit"
        assert new_key in [p.key for p in wb.batch().cards[0].parts]
        digest = wb.digest
    finally:
        wb.close()
    wb = open_workbench(run, "Pat", run_cache)
    try:
        assert wb.state().rebase is None and wb.digest == digest
        assert wb.commit(first) == receipt and wb.commit(change) == after
        assert wb.browse(kind="claim", version=1) == old_rows
    finally:
        wb.close()

    ledger.write_bytes(original)
    wb = open_workbench(run, "Dana", run_cache)
    try:
        wb.commit(Change(id="restore", base=2, rebase=wb.state().rebase.rebase))
        part = wb.card(key).parts[1]
        assert part.outcome.decision == "out" and part.judged.judgement.text == "do not forget me"
        assert wb.handoff().rulings[0].item == draft
    finally:
        wb.close()


def test_carried_rule_applies_to_new_claim(verdict_run):
    run = verdict_run
    cache = run.parent / "cache"
    wb = open_workbench(run, "Dana", cache)
    try:
        rule = Rule(id="r", kind="claim", effect="out", when=[Term(facet="value", values=["approve"])])
        wb.commit(Change(id="rule", base=0, add_rules=[rule]))
    finally:
        wb.close()
    ledger = run / "ledger.jsonl"
    rows = [json.loads(line) for line in ledger.read_text().splitlines()]
    holder = next(r for r in rows if r["claims"] and r["claims"][0]["value"] == "approve")
    holder["claims"][0]["id"] = "new"
    ledger.write_text("".join(json.dumps(r) + "\n" for r in rows))
    wb = open_workbench(run, "Dana", cache)
    try:
        wb.commit(Change(id="rebase", base=1, rebase=fingerprint(run)))
        key = f"claim:{holder['episode_id']}/new"
        assert wb.card(key).parts[1].outcome.by == "rule:r"
        assert wb.policy().rules[0].confirms == 0
        assert wb.batch().cards[0].key == "case:" + holder["case_id"]
    finally:
        wb.close()
