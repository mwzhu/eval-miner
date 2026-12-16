from datetime import UTC, datetime

import pytest

from evalminer.workbench import core
from evalminer.workbench.model import Change, Entry, Judgement, Term
from evalminer.workbench.pool import build_pool

KEY = "claim:synth--1004/f-b30ed328ce65"
PAT = Term(facet="raiser", values=["pat"])
HIGH = Term(facet="severity", values=["high"])
PERSON = Term(facet="raised by", values=["person"])


@pytest.fixture
def pool(findings_run, run_cache):
    return build_pool(findings_run, run_cache)


def commit(pool, state, change):
    entry = Entry(seq=state.seq + 1, at=datetime(2026, 1, 1, tzinfo=UTC), reviewer="Dana",
                  on_version=state.version, lane="direct", change=change, prev="")
    return core.step(lambda _: pool, state, entry)


def judge(pool, state, **judgement):
    return commit(pool, state, Change(id=f"c{state.seq}", base=state.seq, judgements=[Judgement(**judgement)]))


def ladder(pool, **judgement):
    state = judge(pool, core.genesis(pool), item=KEY, **judgement)
    return [(p.say, p.flips, p.change.add_rules[0].when) for p in core.suggest(pool, state, [KEY])]


def test_the_rule_the_expert_picked_is_a_rung(pool):
    rungs = ladder(pool, decision="out", text="deploy", reasons=[PAT])
    assert ("Leave out every finding where raiser is pat", 9, (PAT,)) in rungs
    assert all(PAT in when for _, _, when in rungs)
    assert [flips for _, flips, _ in rungs] == sorted(flips for _, flips, _ in rungs)
    assert 2 <= len(rungs) <= 4


def test_two_chips_offer_the_pair_and_each_broader_half(pool):
    rungs = ladder(pool, decision="out", reasons=[PAT, HIGH])
    says = {say: flips for say, flips, _ in rungs}
    assert says["Leave out every finding where raiser is pat and severity is high"] == 5
    assert says["Leave out every finding where raiser is pat"] == 9
    assert all(PAT in when or HIGH in when for _, _, when in rungs)


def test_filler_words_never_become_a_rule(pool):
    rungs = ladder(pool, decision="out", text="it is not this, drop it")
    assert rungs == ladder(pool, decision="out")
    assert rungs and all(len(when) == 1 and when[0].facet != "mentions" for _, _, when in rungs)


def test_a_note_that_names_a_value_stands_in_for_the_chip(pool):
    rungs = ladder(pool, decision="out", text="comments from a human are fine here")
    assert ("Leave out every finding where raised by is person", 18, (PERSON,)) in rungs
    assert all(PERSON in when for _, _, when in rungs)


def test_an_edit_ladder_sets_the_field(pool):
    rungs = ladder(pool, decision="in", edits={"severity": "low"}, text="too harsh", reasons=[PAT])
    assert ("Set severity to low on every finding where raiser is pat", 5, (PAT,)) in rungs


def test_a_dispute_can_be_narrowed_and_the_judgement_survives(pool):
    state = judge(pool, core.genesis(pool), item=KEY, decision="out", reasons=[PERSON])
    whole = next(p for p in core.suggest(pool, state, [KEY]) if p.change.add_rules[0].when == (PERSON,))
    state = commit(pool, state, whole.change)
    other = "claim:synth--1007/f-f5cd54aaeaf1"
    assert core.decide(pool, state, other).decision == "out"
    state = judge(pool, state, item=other, decision="in")
    assert state.contested
    ways = core.policy(pool, state).contests[0].ways_out
    assert [w.say.split(".")[0] for w in ways] == ["Narrow it", "Narrow it", "Revise 1 earlier judgement to agree with this rule",
                                                   "Retire this rule"]
    assert [(r.row.key, r.judged.decision) for r in ways[2].revises] == [(other, "in")]
    assert [(j.item, j.decision, j.revises is not None) for j in ways[2].change.judgements] == [(other, "out", True)]
    assert not ways[0].revises and not ways[3].revises
    for way in ways[:2]:
        diff = core.preview(lambda _: pool, state, way.change)
        moved = [f for f in diff.flips if (f.before.decision, f.before.edits) != (f.after.decision, f.after.edits)]
        assert way.flips == len(moved) and not way.exceptions
        after = commit(pool, state, way.change)
        assert not after.contested and len(after.rules) == 1
        assert core.decide(pool, after, other).decision == "in" and core.decide(pool, after, KEY).decision == "out"


def test_typed_choice_fields_are_facets_the_expert_cannot_edit(pool):
    backing = next(f for f in pool.facets["claim"] if f.name == "backing")
    assert set(backing.values) == {"corrected", "person"} and not backing.editable
    assert pool.items[KEY].facets["backing"] == "person"
