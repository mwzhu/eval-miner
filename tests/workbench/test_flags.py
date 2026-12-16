"""A change never moves an item out of the set, or breaks a judgement, without the diff saying so."""

import json
from datetime import UTC, datetime

import pytest
import yaml

from evalminer.workbench import core
from evalminer.workbench.model import Change, Entry, Judgement, Outcome, Refusal, Refused, Rule, Term
from evalminer.workbench.pool import build_pool, fingerprint
from evalminer.workbench.session import open_workbench

KEY = "claim:synth--1004/f-b30ed328ce65"
CASE = "case:synth--1004--e4s0"
PAT = ("claim:synth--1013/f-0744c5868931", "claim:synth--1023/f-16dd0c487bfd",
       "claim:synth--1025/f-c8fb683f46ac", "claim:synth--1027/f-c8ec56c94720")
"""The other claims pat raised that are not the only one on their example, plus two that are."""
TWO = "case:synth--1016--e16s0"
QUINNS, BOTS = "claim:synth--1016/f-05471fa3958d", "claim:synth--1016/f-43060a0278e7"


@pytest.fixture
def pool(findings_run, run_cache):
    return build_pool(findings_run, run_cache)


def entry(state, change):
    return Entry(seq=state.seq + 1, at=datetime(2026, 1, 1, tzinfo=UTC), reviewer="Dana",
                 on_version=state.version, lane="direct", change=change, prev="")


def commit(pools, state, **parts):
    pools = pools if callable(pools) else (lambda _, pool=pools: pool)
    return core.step(pools, state, entry(state, Change(id=f"c{state.seq}", base=state.seq, **parts)))


def out_rule(name, kind, facet, *values):
    return Rule(id=name, kind=kind, effect="out", when=(Term(facet=facet, values=values),))


def keep(*keys):
    return [Judgement(item=key, decision="in") for key in keys]


def leave(*keys):
    return [Judgement(item=key, decision="out") for key in keys]


def test_a_rule_on_examples_lists_the_claims_that_leave_with_them(pool):
    change = Change(id="dns", base=0, add_rules=[out_rule("dns", "case", "mentions", "dns")])
    diff = core.preview(lambda _: pool, core.genesis(pool), change)
    assert sorted(f.key for f in diff.flips) == [
        "case:synth--1013--e13s0", "case:synth--1016--e16s0", "claim:synth--1013/f-0744c5868931",
        "claim:synth--1016/f-05471fa3958d", "claim:synth--1016/f-43060a0278e7",
    ]
    assert {f.ships for f in diff.flips} == {(True, False)}
    assert [(f.before, f.after) for f in diff.flips if f.key.startswith("claim:")] == [
        (Outcome(decision="in", by="mined"), Outcome(decision="in", by="mined"))] * 3
    assert (diff.cases_in, diff.claims_in) == ((23, 21), (26, 23))


def test_a_suggested_rule_on_examples_counts_the_claims_that_leave_with_them(pool):
    ones = Term(facet="claims on case", values=("1",))
    gone = Judgement(item="case:synth--1013--e13s0", decision="out", reasons=[ones])
    state = commit(pool, core.genesis(pool), judgements=[gone])
    reach = {p.say: p.flips for p in core.suggest(pool, state, [gone.item], [ones])}
    assert reach["Leave out every example where claims on case is 1"] == 22


def test_a_claim_rule_that_would_empty_a_kept_example_needs_support(findings_run, run_cache):
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        wb.commit(Change(id="kept", base=0, judgements=[*keep(CASE), *leave(PAT[0])]))
        change = Change(id="pat", base=1, add_rules=[out_rule("pat", "claim", "raiser", "pat")])
        with pytest.raises(Refused) as error:
            wb.commit(change)
        refusal = error.value.refusal
        assert (refusal.reason, refusal.items, wb.seq) == ("born_contested", (CASE,), 1)
        assert [e.row.key for e in wb.preview(change).exceptions] == [CASE]
        assert [w.say for w in refusal.ways_out] == [
            "Narrow it. Leave out every finding where corrected by set is yes and raiser is pat",
            "Narrow it. Leave out every finding where file type is not sh and raiser is pat",
            "Revise 1 earlier judgement to agree with this rule",
        ]
        assert [(j.item, j.decision, j.revises) for j in refusal.ways_out[2].change.judgements] == [(CASE, "out", 1)]
        for way in refusal.ways_out:
            assert wb.preview(way.change).refused is None
        receipt = wb.commit(refusal.ways_out[0].change)
        assert receipt.seq == 2 and not receipt.contests
        assert wb.card(CASE).parts[0].outcome == Outcome(decision="in", by="judgement")
    finally:
        wb.close()


def test_a_supported_claim_rule_flags_the_kept_example_it_empties(pool):
    state = commit(pool, core.genesis(pool), judgements=[*keep(CASE), *leave(*PAT)])
    change = Change(id="pat", base=1, add_rules=[out_rule("pat", "claim", "raiser", "pat")])
    diff = core.preview(lambda _: pool, state, change)
    assert diff.refused is None
    assert [(e.row.key, e.rule, e.stands, e.judged.decision) for e in diff.exceptions] == [(CASE, "pat", False, "in")]
    flip = next(f for f in diff.flips if f.key == CASE)
    assert (flip.before, flip.after) == (Outcome(decision="in", by="judgement"), Outcome(decision="out", by="empty"))
    assert flip.ships == (True, False)
    after = core.step(lambda _: pool, state, entry(state, change))
    assert after.contested == () and core.decide(pool, after, CASE) == Outcome(decision="out", by="empty")
    view, = core.policy(pool, after).rules
    assert (view.confirms, [e.row.key for e in view.exceptions], [e.stands for e in view.exceptions]) == (
        4, [CASE], [False])


def test_keeping_an_example_a_rule_already_emptied_disputes_the_rule(pool):
    ruled = commit(pool, core.genesis(pool), add_rules=[out_rule("pat", "claim", "raiser", "pat")])
    assert core.decide(pool, ruled, CASE) == Outcome(decision="out", by="empty") and ruled.contested == ()
    change = Change(id="keep", base=1, judgements=keep(CASE))
    diff = core.preview(lambda _: pool, ruled, change)
    assert [(e.row.key, e.stands) for e in diff.exceptions] == [(CASE, False)]
    kept = core.step(lambda _: pool, ruled, entry(ruled, change))
    assert kept.contested == ("pat",)
    assert core.decide(pool, kept, CASE) == Outcome(decision="out", by="empty")
    contest, = core.policy(pool, kept).contests
    assert [w.say for w in contest.ways_out] == [
        "Narrow it. Leave out every finding where file type is not sh and raiser is pat",
        "Narrow it. Leave out every finding where raiser is pat and top directory is not ci",
        "Revise 1 earlier judgement to agree with this rule",
        "Retire this rule",
    ]
    for way in contest.ways_out:
        assert core.step(lambda _: pool, kept, entry(kept, way.change)).contested == ()
    assert core.next_batch(pool, kept).cards[0].key == CASE


def test_leaving_out_the_last_claim_a_rule_spared_disputes_the_rule(pool):
    state = commit(pool, core.genesis(pool), judgements=keep(TWO))
    state = commit(pool, state, add_rules=[out_rule("quinn", "claim", "raiser", "quinn")])
    assert state.contested == () and core.decide(pool, state, TWO) == Outcome(decision="in", by="judgement")
    change = Change(id="last", base=2, judgements=leave(BOTS))
    diff = core.preview(lambda _: pool, state, change)
    assert [(e.row.key, e.rule, e.stands) for e in diff.exceptions] == [(TWO, "quinn", False)]
    assert core.step(lambda _: pool, state, entry(state, change)).contested == ("quinn",)
    own = commit(pool, commit(pool, core.genesis(pool), judgements=keep(TWO)), judgements=leave(QUINNS, BOTS))
    assert core.decide(pool, own, TWO) == Outcome(decision="out", by="empty")
    assert commit(pool, own, add_rules=[out_rule("quinn", "claim", "raiser", "quinn")]).contested == ()


@pytest.fixture
def narrowed(findings_run, run_cache):
    """Two pools of one run. The first spec offers the severity `trivial`. The re-mine's spec does not."""
    lock = findings_run / "spec.lock.yaml"
    original = lock.read_text()
    spec = yaml.safe_load(original)
    spec["label"]["severities"].append("trivial")
    lock.write_text(yaml.safe_dump(spec, sort_keys=False))
    wide = build_pool(findings_run, run_cache)
    lock.write_text(original)
    narrow = build_pool(findings_run, run_cache)
    return wide, narrow, {wide.fingerprint: wide, narrow.fingerprint: narrow}.__getitem__


def test_a_rebase_sets_aside_a_correction_the_new_run_does_not_offer(narrowed):
    wide, narrow, pools = narrowed
    fix = Judgement(item=KEY, decision="in", edits={"severity": "trivial", "category": "security_safety"})
    state = commit(pools, core.genesis(wide), judgements=[fix])
    assert [c.severity for a in core.admitted(wide, state) for c in a.claims if c.id in KEY] == ["trivial"]
    change = Change(id="rebase", base=1, rebase=narrow.fingerprint)
    preview = core.preview(pools, state, change)
    after = core.step(pools, state, entry(state, change))
    assert [(c.severity, c.category) for a in core.admitted(narrow, after) for c in a.claims if c.id in KEY] == [
        ("high", "security_safety")]
    assert core.decide(narrow, after, KEY).edits == {"category": "security_safety"}
    assert after.judgements[KEY][0].edits == {"severity": "trivial", "category": "security_safety"}
    for diff in (preview, core.compare_pools(wide, state, narrow, after)):
        assert [(r.key, r.outcome.edits) for r in diff.edits_dropped] == [(KEY, {"category": "security_safety"})]
        flip, = diff.flips
        assert (flip.key, flip.before.edits) == (KEY, {"severity": "trivial", "category": "security_safety"})
    first = core.next_batch(narrow, after).cards[0]
    assert (first.key, first.lane, first.why) == (
        CASE, "audit", "The new run does not offer the correction you made. Judge it again.")
    assert after.version == 2
    assert core.compare_pools(narrow, after, wide, state).edits_dropped == ()


def spot(state, change):
    return entry(state, change).model_copy(update={"lane": "spot"})


def test_a_dropped_correction_is_not_counted_as_agreement(narrowed):
    wide, narrow, pools = narrowed
    fix = Judgement(item=KEY, decision="in", edits={"severity": "trivial"})
    checked = Change(id="spot", base=0, judgements=[*keep(CASE), fix])
    state = core.step(pools, core.genesis(wide), spot(core.genesis(wide), checked))
    assert (core.health(wide, state).spot.n, core.health(wide, state).spot.yes) == (1, 0)
    after = commit(pools, state, rebase=narrow.fingerprint)
    assert (core.health(narrow, after).spot.n, core.health(narrow, after).spot.yes) == (1, 0)

    harden = Rule(id="harden", kind="claim", effect="edit", edits={"severity": "high"},
                  when=(Term(facet="raiser", values=("pat",)),))
    ruled = commit(pools, core.genesis(wide), add_rules=[harden])
    disputed = commit(pools, ruled, judgements=[fix])
    assert disputed.contested == ("harden",)
    moved = core.preview(pools, disputed, Change(id="rebase", base=2, rebase=narrow.fingerprint))
    assert moved.refused.reason == "contested"
    retired = commit(pools, disputed, retire_rules=["harden"])
    moved = commit(pools, retired, rebase=narrow.fingerprint)
    with pytest.raises(Refused) as error:
        commit(pools, moved, add_rules=[harden])
    assert (error.value.refusal.reason, error.value.refusal.items) == ("born_contested", (KEY,))


def test_a_correction_replaced_in_the_rebase_itself_is_not_queued(narrowed):
    wide, narrow, pools = narrowed
    state = commit(pools, core.genesis(wide), judgements=[Judgement(item=KEY, decision="in", edits={"severity": "trivial"})])
    again = Judgement(item=KEY, decision="in", edits={"severity": "medium"}, revises=1)
    change = Change(id="rebase", base=1, rebase=narrow.fingerprint, judgements=[again])
    after = core.step(pools, state, entry(state, change))
    assert (after.audit, core.preview(pools, state, change).edits_dropped) == ((), ())
    assert [c.severity for a in core.admitted(narrow, after) for c in a.claims if c.id in KEY] == ["medium"]


def test_a_dropped_correction_comes_back_with_its_value_and_is_queued_each_time_it_drops(narrowed):
    wide, narrow, pools = narrowed
    state = commit(pools, core.genesis(wide), judgements=[Judgement(item=KEY, decision="in", edits={"severity": "trivial"})])
    there = commit(pools, state, rebase=narrow.fingerprint)
    home = commit(pools, there, rebase=wide.fingerprint)
    assert [c.severity for a in core.admitted(wide, home) for c in a.claims if c.id in KEY] == ["trivial"]
    assert KEY in commit(pools, home, rebase=narrow.fingerprint).audit


def test_a_rebase_keeps_a_rule_whose_items_the_new_run_no_longer_has(findings_run, run_cache):
    lock = findings_run / "spec.lock.yaml"
    original = lock.read_text()
    spec = yaml.safe_load(original)
    spec["label"]["severities"].append("trivial")
    lock.write_text(yaml.safe_dump(spec, sort_keys=False))
    wide = build_pool(findings_run, run_cache)
    pats = {k.split("/")[-1] for k, i in wide.items.items() if i.kind == "claim" and i.facets.get("raiser") == "pat"}
    lock.write_text(original)

    def drop(rows):
        for row in rows:
            row["claims"] = [c for c in row["claims"] if c["id"] not in pats]

    remine(findings_run, drop)
    narrow = build_pool(findings_run, run_cache)
    pools = {wide.fingerprint: wide, narrow.fingerprint: narrow}.__getitem__
    soften = Rule(id="soften", kind="claim", effect="edit", edits={"severity": "trivial"},
                  when=(Term(facet="raiser", values=("pat",)),))
    state = commit(pools, core.genesis(wide), add_rules=[soften])
    after = commit(pools, state, rebase=narrow.fingerprint)
    assert (len(pats) > 1, after.rules, core.policy(narrow, after).rules[0].decides) == (True, (soften,), 0)


def test_a_refused_pair_of_rules_names_the_kept_example_they_empty_together(pool):
    state = commit(pool, core.genesis(pool), judgements=keep(TWO))
    pair = [out_rule("quinn", "claim", "raiser", "quinn"), out_rule("bots", "claim", "raiser", "reviewbot")]
    diff = core.preview(lambda _: pool, state, Change(id="pair", base=1, add_rules=pair))
    assert diff.refused.reason == "born_contested"
    assert sorted((e.row.key, e.rule, e.stands) for e in diff.exceptions) == [(TWO, "bots", False), (TWO, "quinn", False)]


def test_a_rebase_waits_for_a_rule_that_sets_a_value_the_new_run_dropped(narrowed):
    wide, narrow, pools = narrowed
    soften = Rule(id="soften", kind="claim", effect="edit", edits={"severity": "trivial"},
                  when=(Term(facet="raiser", values=("pat",)),))
    state = commit(pools, core.genesis(wide), add_rules=[soften])
    change = Change(id="rebase", base=1, rebase=narrow.fingerprint)
    assert core.preview(pools, state, change).refused == Refusal(
        reason="invalid",
        say="Retire this rule first, then apply the new run: “Set severity to trivial on every finding where raiser "
            "is pat”. The new run does not offer trivial for severity.",
    )
    retired = commit(pools, state, retire_rules=["soften"])
    after = commit(pools, retired, rebase=narrow.fingerprint)
    assert (after.fingerprint, after.rules, after.seq) == (narrow.fingerprint, (), 3)


def remine(run, edit):
    ledger = run / "ledger.jsonl"
    rows = [json.loads(line) for line in ledger.read_text().splitlines()]
    edit(rows)
    ledger.write_text("".join(json.dumps(row) + "\n" for row in rows))


def test_a_re_mine_that_rewrites_a_claim_says_which_one(verdict_run):
    cache = verdict_run.parent / "cache"
    wb = open_workbench(verdict_run, "Dana", cache)
    try:
        key, other = [r.key for r in wb.browse(kind="claim").rows if r.facets["value"] == "approve"][:2]
        assert wb.commit(Change(id="one", base=0, judgements=leave(other))).version == 1
    finally:
        wb.close()

    def flip_value(rows):
        claim = next(c for row in rows for c in row["claims"] if key.endswith("/" + c["id"]))
        claim["value"] = "request_changes"

    remine(verdict_run, flip_value)
    wb = open_workbench(verdict_run, "Dana", cache)
    try:
        diff = wb.state().rebase
        assert len(diff.flips) == 0 and diff.cases_in == (26, 26) and diff.claims_in == (26, 26)
        assert [(r.key, r.facets["value"]) for r in diff.rewritten] == [(key, "request_changes")]
        receipt = wb.commit(Change(id="rebase", base=1, rebase=fingerprint(verdict_run)))
        assert receipt.version == 2 and receipt.diff == diff
    finally:
        wb.close()

    with (verdict_run / "ledger.jsonl").open("a") as ledger:
        ledger.write("\n")
    wb = open_workbench(verdict_run, "Dana", cache)
    try:
        same = wb.state().rebase
        assert (same.rebase, len(same.flips), len(same.rewritten)) == (fingerprint(verdict_run), 0, 0)
        assert wb.commit(Change(id="again", base=2, rebase=same.rebase)).version == 2
    finally:
        wb.close()


def test_a_re_mine_that_takes_a_claim_off_one_of_its_examples_says_so(findings_run, run_cache):
    def share(rows):
        row = next(r for r in rows if r["case_id"] == TWO.removeprefix("case:"))
        state = row["state_id"][:-1] + "1"
        rows.append(dict(row, state_id=state, case_id=f"{row['episode_id']}--{state}"))

    remine(findings_run, share)
    twin = "case:synth--1016--e16s1"
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        assert wb.commit(Change(id="one", base=0, judgements=leave(KEY))).version == 1
    finally:
        wb.close()

    def unshare(rows):
        rows[-1]["claims"] = [c for c in rows[-1]["claims"] if not BOTS.endswith("/" + c["id"])]

    remine(findings_run, unshare)
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        diff = wb.state().rebase
        assert len(diff.flips) == 0 and diff.cases_in == (23, 23) and diff.claims_in == (25, 25)
        assert sorted(r.key for r in diff.rewritten) == sorted([BOTS, twin])
        assert wb.commit(Change(id="rebase", base=1, rebase=diff.rebase)).version == 2
    finally:
        wb.close()


def test_retiring_a_rule_makes_a_version_only_when_the_rule_decides_something(pool):
    def counts(state):
        health = core.health(pool, state)
        return state.version, health.cases_in, health.claims_in

    start = core.genesis(pool)
    low = ("claim:synth--1037/f-0316b66510cb", "claim:synth--1046/f-caeb3c926a4b")
    ruled = commit(pool, start, add_rules=[out_rule("low", "claim", "severity", "low")])
    assert counts(start) == (0, 23, 26) and counts(ruled) == (1, 22, 24)
    assert core.policy(pool, ruled).rules[0].decides == 2
    retired = commit(pool, ruled, retire_rules=["low"])
    assert counts(retired) == (2, 23, 26) and retired.digest == start.digest

    judged = commit(pool, ruled, judgements=leave(*low))
    assert counts(judged) == (1, 22, 24) and core.policy(pool, judged).rules[0].decides == 0
    idle = commit(pool, judged, retire_rules=["low"])
    assert counts(idle) == (1, 22, 24) and (idle.rules, idle.seq) == ((), 3)


def test_a_second_correction_lost_on_a_later_re_mine_is_listed_too(findings_run, run_cache):
    lock = findings_run / "spec.lock.yaml"
    spec = yaml.safe_load(lock.read_text())

    def mined(severities, categories):
        label = {**spec["label"], "severities": [*spec["label"]["severities"], *severities],
                 "categories": [*spec["label"]["categories"], *categories]}
        lock.write_text(yaml.safe_dump({**spec, "label": label}, sort_keys=False))
        return build_pool(findings_run, run_cache)

    a, b, c = mined(["trivial"], ["nits"]), mined([], ["nits"]), mined([], [])
    pools = {pool.fingerprint: pool for pool in (a, b, c)}.__getitem__
    fix = Judgement(item=KEY, decision="in", edits={"severity": "trivial", "category": "nits"})
    on_b = commit(pools, commit(pools, core.genesis(a), judgements=[fix]), rebase=b.fingerprint)
    assert core.decide(b, on_b, KEY).edits == {"category": "nits"}
    change = Change(id="again", base=2, rebase=c.fingerprint)
    assert [r.key for r in core.preview(pools, on_b, change).edits_dropped] == [KEY]
    on_c = core.step(pools, on_b, entry(on_b, change))
    assert core.decide(c, on_c, KEY).edits == {}
    assert KEY in on_c.audit


def test_a_history_comparison_within_one_run_lists_no_dropped_correction(narrowed):
    wide, narrow, pools = narrowed
    state = commit(pools, core.genesis(wide), judgements=[Judgement(item=KEY, decision="in", edits={"severity": "trivial"})])
    moved = commit(pools, state, rebase=narrow.fingerprint)
    again = Judgement(item=KEY, decision="in", edits={"severity": "medium"}, revises=1)
    fixed = commit(pools, moved, judgements=[again])
    assert core.compare(narrow, fixed, moved).edits_dropped == ()


def test_a_correction_made_while_moving_to_a_new_run_is_served_when_it_later_drops(narrowed):
    wide, narrow, pools = narrowed

    def stamped(state, change):
        return entry(state, change).model_copy(update={"fingerprint": state.fingerprint})

    start = core.genesis(narrow)
    start = core.step(pools, start, stamped(start, Change(id="kept", base=0, judgements=keep(CASE, KEY))))
    fix = Judgement(item=KEY, decision="in", edits={"severity": "trivial"}, revises=1)
    there = core.step(pools, start, stamped(start, Change(id="move", base=1, rebase=wide.fingerprint, judgements=[fix])))
    back = core.step(pools, there, stamped(there, Change(id="back", base=2, rebase=narrow.fingerprint)))
    first = core.next_batch(narrow, back).cards[0]
    assert (first.key, first.lane, first.why) == (
        CASE, "audit", "The new run does not offer the correction you made. Judge it again.")


def test_a_refused_rule_sent_with_a_re_mine_is_read_against_the_new_run(findings_run, run_cache):
    old = build_pool(findings_run, run_cache)

    def soften(rows):
        for row in rows:
            for claim in row.get("claims", []):
                if claim["id"] in (KEY.split("/")[1], PAT[1].split("/")[1]):
                    claim["severity"] = "low"

    remine(findings_run, soften)
    new = build_pool(findings_run, run_cache)
    pools = {old.fingerprint: old, new.fingerprint: new}.__getitem__
    state = commit(pools, core.genesis(old), judgements=keep(CASE))
    change = Change(id="both", base=1, rebase=new.fingerprint, add_rules=[out_rule("lows", "claim", "severity", "low")])
    with pytest.raises(Refused) as error:
        core.step(pools, state, entry(state, change))
    assert (error.value.refusal.reason, error.value.refusal.items) == ("born_contested", (CASE,))
    preview = core.preview(pools, state, change)
    assert preview.refused.reason == "born_contested"
    assert [(e.rule, e.row.key, e.stands) for e in preview.exceptions] == [("lows", CASE, False)]


def test_a_correction_the_run_cannot_apply_is_not_a_one_off_and_does_not_block_a_rule_for_the_rest(narrowed):
    wide, narrow, pools = narrowed
    keys = (PAT[0], PAT[2], PAT[3])
    fixes = [Judgement(item=key, decision="in", edits={"severity": "trivial"}) for key in keys]
    state = commit(pools, core.genesis(wide), judgements=fixes)
    assert [row.key for group in core.policy(wide, state).one_offs for row in group.rows] == sorted(keys)
    after = commit(pools, state, rebase=narrow.fingerprint)
    assert core.policy(narrow, after).one_offs == ()
    assert core.health(narrow, after).special_cases == 0

    both = [Judgement(item=key, decision="in", edits={"severity": "trivial", "category": "correctness"}) for key in keys]
    after = commit(pools, commit(pools, core.genesis(wide), judgements=both), rebase=narrow.fingerprint)
    offered = [rule.edits for proposal in core.suggest(narrow, after, keys) for rule in proposal.change.add_rules]
    assert offered and all(edits == {"category": "correctness"} for edits in offered)
