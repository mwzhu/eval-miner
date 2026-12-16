import random
from collections import Counter
from datetime import UTC, datetime
from itertools import permutations

import pytest

from evalminer.workbench import core
from evalminer.workbench.model import Change, Entry, Judgement, Outcome, Refused, Rule, Term
from evalminer.workbench.pool import build_pool
from tests.workbench.synth import build_findings_run


@pytest.fixture
def pool(findings_run, run_cache):
    return build_pool(findings_run, run_cache)


def entry(state, change, lane="direct"):
    return Entry(seq=state.seq + 1, at=datetime(2026, 1, 1, tzinfo=UTC), reviewer="Dana",
                 on_version=state.version, lane=lane, change=change, prev="")


def apply(pool, state, lane="direct", **kwargs):
    change = Change(id=f"c{state.seq}", base=state.seq, **kwargs)
    return core.step(lambda _: pool, state, entry(state, change, lane))


def rule(name, field, value, **edits):
    return Rule(id=name, kind="claim", effect="edit" if edits else "out", edits=edits,
                when=(Term(facet=field, values=(value,)),))


def test_empty_overrides_pin_and_provenance_is_a_flip(pool):
    state = core.genesis(pool)
    case = pool.items["case:synth--1004--e4s0"]
    claim, = case.claim_keys
    kept = apply(pool, state, judgements=[Judgement(item=case.key, decision="in")])
    assert kept.version == 0 and kept.digest == state.digest
    assert [f.key for f in core.compare(pool, state, kept).flips] == [case.key]
    out = apply(pool, kept, judgements=[Judgement(item=claim, decision="out")])
    assert out.version == 1
    assert core.decide(pool, out, case.key) == Outcome(decision="out", by="empty")
    diff = core.compare(pool, kept, out)
    assert diff.cases_in == (23, 22) and diff.claims_in == (26, 25)
    assert {f.key for f in diff.flips} == {case.key, claim}
    with pytest.raises(Refused) as error:
        apply(pool, out, judgements=[Judgement(item=claim, decision="in")])
    assert error.value.refusal.reason == "revision"
    back = apply(pool, out, judgements=[Judgement(item=claim, decision="in", revises=2)])
    assert back.version == 2 and back.digest == state.digest


def test_clash_merged_edits_and_subsumption(pool):
    state = core.genesis(pool)
    a = rule("z", "raiser", "pat", severity="critical")
    b = rule("a", "raised by", "person", category="security_safety")
    state = apply(pool, state, add_rules=[a, b])
    key = "claim:synth--1004/f-b30ed328ce65"
    assert core.decide(pool, state, key) == Outcome(
        decision="in", edits={"severity": "critical", "category": "security_safety"}, by="rule:a"
    )
    with pytest.raises(Refused) as error:
        apply(pool, state, add_rules=[rule("c", "raised by", "person", severity="medium")])
    assert error.value.refusal.reason == "clash"
    broad = rule("b", "raiser", "pat", severity="critical")
    broad = broad.model_copy(update={"when": (Term(facet="raiser", values=("pat", "quinn")),)})
    after = apply(pool, state, add_rules=[broad])
    assert core.compare(pool, state, after).dropped_rules == ("z",)
    assert {r.id for r in after.rules} == {"a", "b"}
    with pytest.raises(Refused) as error:
        apply(pool, after, add_rules=[a])
    assert error.value.refusal.reason == "no_effect"


def test_contest_ways_out_and_confirm_threshold(pool):
    state = core.genesis(pool)
    r = rule("r", "severity", "high")
    keys = [i.key for i in pool.items.values() if i.facets.get("severity") == "high"]
    disagree = Judgement(item=keys[0], decision="in", text="this one matters")
    pinned = apply(pool, state, judgements=[disagree])
    with pytest.raises(Refused) as error:
        apply(pool, pinned, add_rules=[r])
    refusal = error.value.refusal
    assert refusal.reason == "born_contested" and refusal.items == (keys[0],)
    assert refusal.ways_out
    for way in refusal.ways_out:
        assert not core.preview(lambda _: pool, pinned, way.change).refused
    disputed = apply(pool, apply(pool, state, add_rules=[r]), judgements=[disagree])
    assert disputed.contested == ("r",)
    with pytest.raises(Refused) as error:
        apply(pool, disputed, export=True)
    assert error.value.refusal.reason == "contested" and error.value.refusal.ways_out
    for key in keys[1:5]:
        assert disputed.contested
        disputed = apply(pool, disputed, judgements=[Judgement(item=key, decision="out")])
    assert not disputed.contested
    assert apply(pool, disputed, export=True).version == disputed.version


def test_a_keep_that_corrects_the_tag_a_rule_reads_is_no_exception_to_the_rule(pool):
    r = rule("r", "severity", "high")
    key = next(i.key for i in pool.items.values() if i.facets.get("severity") == "high")
    ruled = apply(pool, core.genesis(pool), add_rules=[r])

    corrected = apply(pool, ruled, judgements=[Judgement(item=key, decision="in", edits={"severity": "medium"})])
    kept_as_high = apply(pool, ruled, judgements=[Judgement(item=key, decision="in", edits={"category": "security_safety"})])

    assert (corrected.contested, core.decide(pool, corrected, key).decision) == ((), "in")
    assert apply(pool, corrected, export=True).version == corrected.version
    assert kept_as_high.contested == ("r",)


def high_findings(pool):
    return [k for k, item in pool.items.items() if item.facets.get("severity") == "high"]


def test_the_ladder_still_offers_a_rule_after_a_keep_that_corrected_its_tag(pool):
    a, b, *_ = high_findings(pool)
    kept = Judgement(item=a, decision="in", edits={"severity": "medium"})
    left = Judgement(item=b, decision="out", reasons=[Term(facet="severity", values=["high"])])
    state = apply(pool, core.genesis(pool), judgements=[kept, left])

    offered = [p for p in core.suggest(pool, state, [b])
               if [r.when for r in p.change.add_rules] == [(Term(facet="severity", values=("high",)),)]]

    assert [(p.confirms, p.exceptions) for p in offered] == [(1, ())]


def test_policy_lists_a_keep_that_corrected_its_tag_as_a_one_off(pool):
    a, *_ = high_findings(pool)
    ruled = apply(pool, core.genesis(pool), add_rules=[rule("r", "severity", "high")])
    state = apply(pool, ruled, judgements=[Judgement(item=a, decision="in", edits={"severity": "medium"}, text="not high")])

    policy = core.policy(pool, state)

    assert [(group.reason, [row.key for row in group.rows]) for group in policy.one_offs] == [("not high", [a])]
    assert policy.rules[0].exceptions == ()
    assert core.health(pool, state).special_cases == 1


def refused(pool, state, **change):
    with pytest.raises(Refused) as error:
        apply(pool, state, **change)
    return error.value.refusal


def test_ways_out_are_offered_for_one_added_rule_and_not_for_several(pool):
    a, *_ = high_findings(pool)
    state = apply(pool, core.genesis(pool), judgements=[Judgement(item=a, decision="in")])
    sev, cat = rule("sev", "severity", "high"), rule("cat", "category", pool.items[a].facets["category"])

    one, several = refused(pool, state, add_rules=[sev]), refused(pool, state, add_rules=[sev, cat])

    assert (one.reason, several.reason) == ("born_contested", "born_contested")
    assert one.ways_out[-1].say == "Revise 1 earlier judgement to agree with this rule"
    assert several.ways_out == ()


def test_no_way_out_is_offered_for_a_change_that_moves_to_another_run(pool, tmp_path):
    smaller = build_findings_run(tmp_path / "smaller", episodes=40)
    other = build_pool(smaller, smaller.parent / "cache")
    pools = {pool.fingerprint: pool, other.fingerprint: other}.__getitem__
    a = next(k for k in high_findings(pool) if k in other.items)
    sev, keep = rule("sev", "severity", "high"), Judgement(item=a, decision="in")
    kept = apply(pool, core.genesis(pool), judgements=[keep])
    disputed = apply(pool, apply(pool, core.genesis(pool), add_rules=[sev]), judgements=[keep])

    def refusal(state, **change):
        with pytest.raises(Refused) as error:
            core.step(pools, state, entry(state, Change(id="c", base=state.seq, **change)))
        return error.value.refusal.reason, len(error.value.refusal.ways_out)

    assert refusal(kept, add_rules=[sev]) == ("born_contested", 3)
    assert refusal(kept, add_rules=[sev], rebase=other.fingerprint) == ("born_contested", 0)
    assert refusal(disputed, export=True) == ("contested", 4)
    assert refusal(disputed, rebase=other.fingerprint) == ("contested", 0)
    full, last = core.genesis(pool), rule("last", "mentions", "cannot")
    for word in ("backup", "before", "check", "compares", "container", "critical", "deleted", "group", "policy", "admin",
                 "because", "argument"):
        full = apply(pool, full, add_rules=[rule(word, "mentions", word)])
    assert refusal(full, add_rules=[last]) == ("budget", 4)
    assert refusal(full, add_rules=[last], rebase=other.fingerprint) == ("budget", 0)


def test_a_way_out_names_every_judgement_it_replaces_and_commits(pool):
    a, b, *_ = high_findings(pool)
    first = apply(pool, core.genesis(pool), judgements=[Judgement(item=a, decision="in")])
    state = apply(pool, first, judgements=[Judgement(item=b, decision="in")])
    corrected = Judgement(item=a, decision="in", edits={"severity": "medium"}, revises=1)

    refusal = refused(pool, state, judgements=[corrected], add_rules=[rule("sev", "severity", "high")])
    revise = refusal.ways_out[-1]
    after = core.step(lambda _: pool, state, entry(state, revise.change))

    assert (refusal.reason, refusal.items) == ("born_contested", (b,))
    assert revise.say == "Revise 2 earlier judgements to agree with this rule"
    assert sorted((j.item, j.decision, j.revises) for j in revise.change.judgements) == sorted([(a, "out", 1), (b, "out", 2)])
    assert sorted((e.row.key, e.seq) for e in revise.revises) == sorted([(a, 1), (b, 2)])
    assert ([r.id for r in after.rules], after.contested) == (["sev"], ())


def to_security(name="r"):
    return rule(name, "severity", "high", category="security_safety")


def test_a_keep_that_corrects_a_tag_an_edit_rule_reads_is_no_exception_to_that_rule(pool):
    a = next(k for k in high_findings(pool) if pool.items[k].facets["category"] == "correctness")
    ruled = apply(pool, core.genesis(pool), add_rules=[to_security()])

    moved = apply(pool, ruled, judgements=[Judgement(item=a, decision="in", edits={"severity": "medium"})])
    as_mined = apply(pool, ruled, judgements=[Judgement(item=a, decision="in")])

    assert (moved.contested, as_mined.contested) == ((), ("r",))
    assert core.decide(pool, moved, a) == Outcome(decision="in", edits={"severity": "medium"}, by="judgement")


def test_a_keep_that_changes_the_tag_an_edit_rule_sets_is_an_exception_to_that_rule(pool):
    a, *_ = high_findings(pool)
    ruled = apply(pool, core.genesis(pool), add_rules=[rule("r", "severity", "high", severity="critical")])

    state = apply(pool, ruled, judgements=[Judgement(item=a, decision="in", edits={"severity": "medium"})])

    assert state.contested == ("r",)
    assert [e.row.key for e in core.policy(pool, state).rules[0].exceptions] == [a]


def test_a_keep_that_carries_what_an_edit_rule_sets_confirms_it_whatever_else_it_corrects(pool):
    a, b, c, d, e = [k for k, item in pool.items.items()
                     if item.facets.get("category") == "correctness" and item.facets["severity"] != "critical"][:5]
    critical = {"severity": "critical"}
    state = apply(pool, core.genesis(pool), judgements=[
        *(Judgement(item=k, decision="in", edits=critical) for k in (a, b, c)),
        Judgement(item=d, decision="in", edits={**critical, "category": "security_safety"}),
        Judgement(item=e, decision="in")])

    after = apply(pool, state, add_rules=[rule("r", "category", "correctness", severity="critical")])
    view, = core.policy(pool, after).rules

    assert (view.confirms, [x.row.key for x in view.exceptions], after.contested) == (4, [e], ())
    assert apply(pool, after, export=True).version == after.version


def test_policy_lists_a_rejection_that_only_an_edit_rule_matches_as_a_one_off(pool):
    a = next(k for k in high_findings(pool) if pool.items[k].facets["category"] == "correctness")
    ruled = apply(pool, core.genesis(pool), add_rules=[to_security()])
    state = apply(pool, ruled, judgements=[Judgement(item=a, decision="out", text="not a finding")])

    policy = core.policy(pool, state)

    assert [(group.reason, [row.key for row in group.rows]) for group in policy.one_offs] == [("not a finding", [a])]
    assert policy.rules[0].exceptions == ()


def test_policy_lists_a_corrected_claim_that_protects_its_example_once_under_the_rule(pool):
    claim = "claim:synth--1016/f-05471fa3958d"
    on_examples = Rule(id="c", kind="case", effect="out", when=(Term(facet="claims on case", values=("2",)),))
    ruled = apply(pool, core.genesis(pool), add_rules=[on_examples])
    state = apply(pool, ruled, judgements=[Judgement(item=claim, decision="in", edits={"severity": "medium"})])

    policy = core.policy(pool, state)

    assert [e.row.key for e in policy.rules[0].exceptions] == [claim]
    assert policy.one_offs == ()


HIGH = "Leave out every finding where severity is high"


def test_a_tidy_rule_needs_three_special_cases_that_side_with_it(pool):
    a, b, c, d, *_ = [k for k in high_findings(pool) if pool.items[k].facets["category"] == "correctness"]
    left = [Judgement(item=k, decision="out") for k in (b, c)]
    says_nothing = Judgement(item=a, decision="in", edits={"severity": "medium"})
    two = apply(pool, core.genesis(pool), judgements=left)
    two_and_one_that_says_nothing = apply(pool, core.genesis(pool), judgements=[*left, says_nothing])
    three = apply(pool, core.genesis(pool), judgements=[*left, Judgement(item=d, decision="out")])

    assert core.suggest(pool, two, [b, c]) == []
    assert core.suggest(pool, two_and_one_that_says_nothing, [a, b, c]) == []
    assert HIGH in [p.say for p in core.suggest(pool, three, [b, c, d])]


def test_a_tidy_rule_makes_no_exception(pool):
    kept = pool.items["case:synth--1004--e4s0"]
    left = [k for k in high_findings(pool) if k not in kept.claim_keys][:4]
    another = next(k for k in high_findings(pool) if k not in left and k not in kept.claim_keys)
    high = Term(facet="severity", values=("high",))
    rejected = [Judgement(item=k, decision="out", reasons=[high]) for k in left]
    empties_a_kept_example = apply(pool, core.genesis(pool), judgements=[*rejected, Judgement(item=kept.key, decision="in")])
    disagrees_with_a_keep = apply(pool, core.genesis(pool), judgements=[*rejected, Judgement(item=another, decision="in")])

    for state, exception in ((empties_a_kept_example, kept.key), (disagrees_with_a_keep, another)):
        after_one_judgement, = [p for p in core.suggest(pool, state, left[:1]) if p.say == HIGH]
        assert [e.row.key for e in after_one_judgement.exceptions] == [exception]
        assert HIGH not in [p.say for p in core.suggest(pool, state, left)]


def test_a_tidy_rule_counts_each_special_case_once(pool):
    b, c, d, *_ = [k for k in high_findings(pool) if pool.items[k].facets["category"] == "correctness"]
    state = apply(pool, core.genesis(pool), judgements=[Judgement(item=k, decision="out") for k in (b, c, d)])

    assert HIGH in [p.say for p in core.suggest(pool, state, [b, c, d])]
    assert core.suggest(pool, state, [b, b, b]) == []


def test_a_proposal_lists_a_kept_example_that_it_empties_as_a_judgement_that_does_not_stand(pool):
    kept = pool.items["case:synth--1004--e4s0"]
    left = [k for k in high_findings(pool) if k not in kept.claim_keys][:4]
    high = Term(facet="severity", values=("high",))
    state = apply(pool, core.genesis(pool), judgements=[
        Judgement(item=kept.key, decision="in"), *(Judgement(item=k, decision="out", reasons=[high]) for k in left)])

    offered, = [p for p in core.suggest(pool, state, left[:1]) if [r.when for r in p.change.add_rules] == [(high,)]]
    after = core.step(lambda _: pool, state, entry(state, offered.change))

    assert core.decide(pool, after, kept.key) == Outcome(decision="out", by="empty")
    assert (offered.flips, offered.cases_emptied, offered.kept_emptied) == (16, 5, 1)
    assert [(e.row.key, e.stands) for e in offered.exceptions] == [(kept.key, False)]


def test_a_proposal_counts_the_examples_that_return_and_were_not_judged(pool):
    keep = Judgement(item=high_findings(pool)[0], decision="in")
    kept = Judgement(item="case:synth--1013--e13s0", decision="in")
    ruled = apply(pool, core.genesis(pool), add_rules=[rule("sev", "severity", "high")])
    disputed = apply(pool, ruled, judgements=[keep, kept])

    retire = refused(pool, disputed, export=True).ways_out[-1]
    after = core.step(lambda _: pool, disputed, entry(disputed, retire.change))

    back = [key for key, item in pool.items.items() if item.kind == "case"
            and (core.decide(pool, disputed, key).decision, core.decide(pool, after, key).decision) == ("out", "in")]
    assert (retire.say, retire.flips, retire.cases_emptied, retire.cases_returned) == ("Retire this rule", 20, 0, 6)
    assert (len(back), [key for key in back if key in disputed.judgements]) == (7, ["case:synth--1013--e13s0"])
    assert (core.health(pool, disputed).cases_in, core.health(pool, after).cases_in) == (16, 23)


def test_a_way_out_counts_a_kept_example_that_it_empties(pool):
    kept = pool.items["case:synth--1004--e4s0"]
    answer, = kept.claim_keys
    state = apply(pool, core.genesis(pool), judgements=[Judgement(item=kept.key, decision="in"),
                                                        Judgement(item=answer, decision="in")])

    revise = refused(pool, state, add_rules=[rule("sev", "severity", "high")]).ways_out[-1]
    after = core.step(lambda _: pool, state, entry(state, revise.change))

    assert (revise.say, revise.kept_emptied, revise.exceptions) == (
        "Revise 1 earlier judgement to agree with this rule", 1, ())
    assert core.decide(pool, after, kept.key) == Outcome(decision="out", by="empty")


def shipped(pool, state):
    """The exported set, read from what `admitted` would write."""
    keys = set()
    for row in core.admitted(pool, state):
        keys.add(f"case:{row.case.id}")
        keys.update(f"claim:{row.case.episode_id}/{claim.id}" for claim in row.claims)
    return keys


def _holds(item, facets, term):
    return any(w in item.words for w in term.values) if term.facet == "mentions" else facets.get(term.facet) in term.values


def _hit(item, r):
    return item.kind == r.kind and all(_holds(item, item.facets, t) for t in r.when)


def stances(pool, state, r):
    """Each judgement on an item the rule matches: its key, the judgement, whether the item still matches the rule
    as the expert kept it, and whether the judgement carries the values an edit rule sets."""
    for key, (j, _) in state.judgements.items():
        item = pool.items.get(key)
        if item is None or not _hit(item, r):
            continue
        offered = {f.name: f.values for f in pool.facets[item.kind] if f.editable and f.name in item.facets}
        kept_as = {**item.facets, **{f: v for f, v in j.edits.items() if v in offered.get(f, ()) and f not in r.edits}}
        still = all(_holds(item, kept_as, t) for t in r.when)
        carries = r.effect == "edit" and all(j.edits.get(f, item.facets.get(f)) == v for f, v in r.edits.items())
        yield key, j, still, carries


def support(pool, state, r):
    """Confirms of a rule and the judgements it disagrees with, counted without the engine's own bookkeeping."""
    confirms, against = 0, set()
    for key, j, still, carries in stances(pool, state, r):
        if j.decision == "out":
            confirms += r.effect == "out"
        elif carries:
            confirms += 1
        elif still:
            against.add(key)
    for key, (j, _) in state.judgements.items():
        item = pool.items.get(key)
        if item is None or j.decision != "in" or r.effect != "out":
            continue
        if item.kind == "claim" and r.kind == "case":
            if any(h not in state.judgements and _hit(pool.items[h], r) for h in item.holders):
                against.add(key)
        if item.kind == "case" and r.kind == "claim" and core.decide(pool, state, key).by == "empty":
            if any(c not in state.judgements and pool.items[c].mined == "in" and _hit(pool.items[c], r)
                   for c in item.claim_keys):
                against.add(key)
    return confirms, against


def test_random_corrections_match_the_plain_count_of_support(pool):
    rng = random.Random(5)
    claims = [k for k, item in pool.items.items() if item.kind == "claim"]
    fields = {f.name: f.values for f in pool.facets["claim"] if f.editable}
    state = core.genesis(pool)
    seen = Counter()
    for n in range(400):
        roll = rng.random()
        if roll < .6:
            key = rng.choice(claims)
            previous = state.judgements.get(key)
            edits = {f: rng.choice(values) for f, values in fields.items() if rng.random() < .25}
            parts = dict(judgements=[Judgement(item=key, decision="in" if edits or rng.random() < .05 else "out",
                                               edits=edits, revises=previous[1].seq if previous else None)])
        elif roll < .88 or not state.rules:
            read, sets = rng.choice(list(fields)), rng.choice([None, *fields])
            edits = {sets: rng.choice(fields[sets])} if sets else {}
            parts = dict(add_rules=[Rule(id=f"rule-{n}", kind="claim", effect="edit" if edits else "out", edits=edits,
                                         when=(Term(facet=read, values=(rng.choice(fields[read]),)),))])
        else:
            parts = dict(retire_rules=state.contested or (rng.choice(state.rules).id,))
        change = Change(id=str(n), base=state.seq, **parts)
        try:
            state = core.step(lambda _: pool, state, entry(state, change))
        except Refused as error:
            if error.refusal.reason == "born_contested":
                confirms, against = support(pool, state, change.add_rules[0])
                assert len(against) > confirms // 4
                seen["a rule is refused at birth"] += 1
            continue
        assert not any(r.id in state.contested for r in change.add_rules)
        views = {view.rule.id: view for view in core.policy(pool, state).rules}
        for r in state.rules:
            confirms, against = support(pool, state, r)
            assert (views[r.id].confirms, {e.row.key for e in views[r.id].exceptions}) == (confirms, against)
            assert (r.id in state.contested) == (len(against) > confirms // 4)
            for _, j, still, carries in stances(pool, state, r):
                if j.decision == "in" and not still:
                    seen[r.effect, "a confirm stays" if carries else "an exception goes"] += 1
    reached = (("out", "an exception goes"), ("edit", "an exception goes"), ("edit", "a confirm stays"),
               "a rule is refused at birth")
    assert [name for name in reached if not seen[name]] == []


TASTE = {"case": Term(facet="claims on case", values=("2",)), "claim": Term(facet="raiser", values=("pat",))}


def random_change(rng, pool, state, n):
    """One random step by a reviewer who mostly leaves out what TASTE names, and the name of what it tries."""
    def when(kind):
        if rng.random() < .5:
            return (TASTE[kind],)
        facets = rng.sample(pool.facets[kind], k=rng.choice([1, 1, 2]))
        return tuple(sorted((Term(facet=f.name, values=(rng.choice(f.values),)) for f in facets), key=lambda t: t.facet))

    roll = rng.random()
    if n % 70 == 69:
        return "rebase", dict(rebase="next")
    if roll < .55:
        claims = [k for k, i in pool.items.items() if i.kind == "claim"]
        key = rng.choice(list(pool.items) if rng.random() < .5 else claims)
        item, previous = pool.items[key], state.judgements.get(key)
        disliked = item.kind in TASTE and item.facets[TASTE[item.kind].facet] in TASTE[item.kind].values
        decision = "in" if disliked == (rng.random() < .15) else "out"
        edits = {}
        if decision == "in" and key in claims and rng.random() < .3:
            edits = {"severity": rng.choice(["low", "medium", "high"])}
        return "judge", dict(judgements=[Judgement(item=key, decision=decision, edits=edits,
                                                   revises=previous[1].seq if previous else None)])
    if roll < .67:
        return "claim rule", dict(add_rules=[Rule(id=f"rule-{n}", kind="claim", effect="out", when=when("claim"))])
    if roll < .73:
        return "example rule", dict(add_rules=[Rule(id=f"rule-{n}", kind="case", effect="out", when=when("case"))])
    if roll < .81:
        field = rng.choice([f for f in pool.facets["claim"] if f.editable])
        return "edit rule", dict(add_rules=[Rule(id=f"rule-{n}", kind="claim", effect="edit", when=when("claim"),
                                                 edits={field.name: rng.choice(field.values)})])
    if roll < .93 and state.rules:
        return "retire", dict(retire_rules=state.contested or (rng.choice(state.rules).id,))
    return "export", dict(export=True)


def test_random_history_preserves_f_and_b(pool, tmp_path):
    smaller = build_findings_run(tmp_path / "smaller", episodes=40)
    other = build_pool(smaller, smaller.parent / "cache")
    assert pool.items.keys() - other.items.keys() and other.items.keys() & pool.items.keys()
    pools = {pool.fingerprint: pool, other.fingerprint: other}.__getitem__
    absent = Outcome(decision="out", by="mined")
    rng = random.Random(8)
    state = core.genesis(pool)
    seen = Counter()
    for n in range(420):
        old = pools(state.fingerprint)
        name, parts = random_change(rng, old, state, n)
        if name == "rebase":
            parts = dict(rebase=(other if old is pool else pool).fingerprint)
        change = Change(id=str(n), base=state.seq, **parts)
        diff = core.preview(pools, state, change, entry(state, change))
        try:
            after = core.step(pools, state, entry(state, change))
        except Refused as error:
            assert diff.refused == error.refusal
            continue
        seen[name] += 1
        new = pools(after.fingerprint)
        assert diff.refused is None
        assert diff == core.compare_pools(old, state, new, after)

        left, right = shipped(old, state), shipped(new, after)
        assert {f.key for f in diff.flips if f.ships[0] != f.ships[1]} == left ^ right
        assert all(f.ships == (f.key in left, f.key in right) for f in diff.flips)
        assert diff.cases_in == tuple(sum(k.startswith("case:") for k in keys) for keys in (left, right))
        assert diff.claims_in == tuple(sum(k.startswith("claim:") for k in keys) for keys in (left, right))
        assert {f.key for f in diff.flips} == {
            k for k in old.items.keys() | new.items.keys()
            if (core.decide(old, state, k) if k in old.items else absent)
            != (core.decide(new, after, k) if k in new.items else absent) or (k in left) != (k in right)
        }
        seen["left with its example"] += any(f.before == f.after for f in diff.flips)

        assert len(after.rules) <= 12 and all(1 <= len(r.when) <= 3 for r in after.rules)
        for broad, narrow in permutations(after.rules, 2):
            if (broad.kind, broad.effect, broad.edits) == (narrow.kind, narrow.effect, narrow.edits):
                terms = {t.facet: set(t.values) for t in narrow.when}
                assert not all(t.facet in terms and terms[t.facet] <= set(t.values) for t in broad.when)
        flagged = set()
        views = {view.rule.id: view for view in core.policy(new, after).rules}
        for r in after.rules:
            confirms, against = support(new, after, r)
            assert (r.id in after.contested) == (len(against) > confirms // 4)
            assert (views[r.id].confirms, {e.row.key for e in views[r.id].exceptions}) == (confirms, against)
            flagged |= {k for k in against if (new.items[k].kind, r.kind) == ("case", "claim")}
            if r in change.add_rules:
                assert any(f.key not in after.judgements and (
                    f.after.by == "rule:" + r.id or any(f.after.edits.get(k) == v for k, v in r.edits.items())
                ) for f in diff.flips)
        assert not change.export or not (after.contested or state.contested)
        assert {e.row.key for view in core.policy(new, after).rules for e in view.exceptions if not e.stands} == flagged

        for k, (j, e) in after.judgements.items():
            if k in state.judgements and e.seq == after.seq:
                assert j.revises == state.judgements[k][1].seq
            if k not in new.items:
                continue
            item, outcome = new.items[k], core.decide(new, after, k)
            if outcome.by == "empty":
                assert item.kind == "case"
                assert all(core.decide(new, after, c).decision == "out" for c in item.claim_keys)
                taken = [c for c in item.claim_keys if c not in after.judgements and new.items[c].mined == "in"]
                assert (k in flagged) == (j.decision == "in" and bool(taken))
                seen["kept example emptied"] += k in flagged
            else:
                edits = {f: v for f, v in j.edits.items() if item.facets[f] != v}
                assert (outcome.decision, outcome.edits, outcome.by) == (j.decision, edits, "judgement")
        assert after.judgements.keys() == state.judgements.keys() | {j.item for j in change.judgements}
        state = after
    reached = ("judge", "claim rule", "example rule", "edit rule", "retire", "export", "rebase",
               "left with its example", "kept example emptied")
    assert [name for name in reached if not seen[name]] == []


def test_suggestion_ladder_and_policy(pool):
    key = "claim:synth--1004/f-b30ed328ce65"
    j = Judgement(item=key, decision="out", text="deploy", reasons=[Term(facet="raiser", values=["pat"])])
    state = apply(pool, core.genesis(pool), judgements=[j])
    proposals = core.suggest(pool, state, [key])
    assert 2 <= len(proposals) <= 4
    assert [p.flips for p in proposals] == sorted(p.flips for p in proposals)
    assert len({p.id for p in proposals}) == len(proposals)
    assert core.policy(pool, state).one_offs[0].reason == "deploy"
    seen = set()
    for p in proposals:
        assert p.confirms == 1 and not p.exceptions
        assert p.say.startswith("Leave out every finding where ")
        assert p.change.base == 1 and p.change.id
        after = core.step(lambda _: pool, state, entry(state, p.change))
        diff = core.preview(lambda _: pool, state, p.change)
        assert diff == core.compare(pool, state, after)
        assert p.flips == len(diff.flips) and len(p.sample) == min(p.flips, 5)
        assert p.cases_emptied == sum(f.after.by == "empty" for f in diff.flips)
        assert after.version == 2
        assert core.policy(pool, after).rules[0].confirms == 1
        assert core.next_batch(pool, after).cards[0].lane == "audit"
        seen.add(frozenset(f.key for f in diff.flips))
    assert len(seen) == len(proposals)


def test_lanes_cards_trust_and_browse(pool):
    state = core.genesis(pool)
    batch = core.next_batch(pool, state)
    assert batch == core.next_batch(pool, state)
    assert [c.lane for c in batch.cards] == ["cover", "spot", "spot", "spot", "leftout"]
    assert len({pool.items[c.key].episode_id for c in batch.cards}) == 5
    assert batch.health.trust == 0 and not batch.health.ready
    spot = batch.cards[3]
    calls = [Judgement(item=p.key, decision="in") for p in spot.parts if p.kind != "draft"]
    state = apply(pool, state, "spot", judgements=calls)
    stats = core.health(pool, state)
    assert stats.spot.n == stats.spot.yes == stats.judged == 1
    assert stats.trust == pytest.approx((1 + 22 / (1 + 1.28155156554**2)) / 23)
    remaining = next(v for v in ("high", "medium", "critical") if
                     all(p.fields.get("severity") != v for p in spot.parts))
    state = apply(pool, state, add_rules=[rule("r", "severity", remaining)])
    assert core.health(pool, state).spot.n == 0
    draft = next(i.key for i in pool.items.values() if i.kind == "draft")
    state = apply(pool, state, "leftout", judgements=[Judgement(item=draft, decision="in")])
    stats = core.health(pool, state)
    assert stats.missed.n == stats.missed.yes == stats.waiting == 1
    page = core.browse(pool, state, waiting=True, decision="in", by="judgement", kind="draft")
    assert page.total == 1 and page.rows[0].key == draft
    page = core.browse(pool, state, q="ERREXIT", where=[Term(facet="raiser", values=["pat"])], kind="claim")
    part = core.card(pool, state, page.rows[0].key).parts[1]
    assert part.key == "claim:synth--1004/f-b30ed328ce65"
    assert part.editable["severity"] == ("critical", "high", "medium", "low")
    assert part.fields["severity"] == "high"
    assert any(c.say == "raiser is pat" for c in part.chips)
    assert core.browse(pool, state, offset=4, limit=6).rows == core.browse(pool, state).rows[4:10]


def test_verdict_batch_and_rule(verdict_run):
    pool = build_pool(verdict_run, verdict_run.parent / "cache")
    state = core.genesis(pool)
    assert len(core.next_batch(pool, state).cards) == 5
    key = next(k for k, i in pool.items.items() if i.facets.get("value") == "approve")
    state = apply(pool, state, judgements=[Judgement(item=key, decision="out")])
    assert all("verdict" in p.say for p in core.suggest(pool, state, [key]))
    after = apply(pool, state, add_rules=[rule("v", "value", "approve")])
    stats = core.health(pool, after)
    assert 0 < stats.cases_in == stats.claims_in < 26
    assert core.policy(pool, after).rules[0].say == "Leave out every verdict where value is approve"


def test_budget_merges_are_replayable(pool):
    words = ("backup", "before", "check", "compares", "container", "critical", "deleted", "group", "policy",
             "admin", "because", "argument", "cannot")
    state = core.genesis(pool)
    for word in words[:12]:
        state = apply(pool, state, add_rules=[rule(word, "mentions", word)])
    assert len(state.rules) == 12
    with pytest.raises(Refused) as error:
        apply(pool, state, add_rules=[rule("last", "mentions", words[-1])])
    refusal = error.value.refusal
    assert refusal.reason == "budget" and refusal.ways_out
    for way in refusal.ways_out:
        merged = core.step(lambda _: pool, state, entry(state, way.change))
        assert merged.digest == state.digest and len(merged.rules) == 11
        assert len(way.change.add_rules[0].when[0].values) == 2


def test_no_hidden_rule_in_combined_change(pool):
    state = core.genesis(pool)
    out = rule("all", "raised by", "person")
    out = out.model_copy(update={"when": (Term(facet="raised by", values=["agent", "person"]),)})
    cases = Rule(id="cases", kind="case", effect="out", when=[Term(facet="status", values=["admitted"])])
    with pytest.raises(Refused) as error:
        apply(pool, state, add_rules=[out, cases])
    assert error.value.refusal.reason == "no_effect"


def test_policy_tidy_exceptions_and_contest_views(pool):
    keys = [k for k, item in pool.items.items() if item.facets.get("severity") == "high"]
    calls = [Judgement(item=key, decision="out", text="same reason") for key in keys[:4]]
    state = apply(pool, core.genesis(pool), judgements=calls)
    policy = core.policy(pool, state)
    assert [len(g.rows) for g in policy.one_offs] == [4]
    assert policy.tidy and all(p.confirms >= 3 and not p.exceptions for p in policy.tidy)
    state = apply(pool, state, judgements=[Judgement(item=keys[4], decision="in", text="exception")])
    change = Change(id="wide", base=2, add_rules=[rule("high", "severity", "high")])
    diff = core.preview(lambda _: pool, state, change)
    assert not diff.refused and diff.exceptions[0].judged.text == "exception"
    assert diff.exceptions[0].seq == 2 and diff.exceptions[0].reviewer == "Dana"
    state = core.step(lambda _: pool, state, entry(state, change))
    state = apply(pool, state, judgements=[Judgement(item=keys[5], decision="in")])
    contest, = core.policy(pool, state).contests
    assert contest.confirms == 4 and len(contest.exceptions) == 2 and contest.ways_out
    assert core.next_batch(pool, state).cards[0].key == pool.items[keys[4]].card
    for way in contest.ways_out:
        after = core.step(lambda _: pool, state, entry(state, way.change))
        assert not after.contested


def test_validation_is_atomic_and_full_coverage_is_ready(pool):
    state = core.genesis(pool)
    key = "claim:synth--1004/f-b30ed328ce65"
    for invalid in (
        Judgement(item=key, decision="out", edits={"severity": "medium"}),
        Judgement(item=key, decision="in", edits={"severity": "unknown"}),
        Judgement(item=key, decision="in", edits={"kind": "change"}),
        Judgement(item=key, decision="in", reasons=[Term(facet="raiser", values=["quinn"])]),
    ):
        with pytest.raises(Refused) as error:
            apply(pool, state, judgements=[Judgement(item=pool.items[key].card, decision="in"), invalid])
        assert error.value.refusal.reason == "invalid" and not state.judgements
    judged = apply(pool, state, judgements=[Judgement(item=i.key, decision="in")
                                            for i in pool.items.values() if i.mined == "in"])
    health = core.health(pool, judged)
    assert health.judged == health.cases_in == 23 and health.trust == 1 and health.ready


def test_last_unreviewed_family_gets_a_spot_and_reasons_rotate(pool):
    state = core.genesis(pool)
    first = core.next_batch(pool, state).cards[-1]
    draft = next(p for p in first.parts if p.kind == "draft" and p.mined.why == first.why)
    state = apply(pool, state, "leftout", judgements=[Judgement(item=draft.key, decision="out")])
    second = core.next_batch(pool, state).cards[-1]
    assert second.lane == "leftout" and second.why != first.why
    remaining = "case:synth--1004--e4s0"
    calls = [Judgement(item=i.key, decision="in") for i in pool.items.values()
             if i.mined == "in" and i.card != remaining]
    state = apply(pool, state, judgements=calls)
    assert [(c.key, c.lane) for c in core.next_batch(pool, state).cards if c.key == remaining] == [(remaining, "spot")]


def test_comparison_can_go_back_before_a_disagreeing_judgement(pool):
    key = "claim:synth--1004/f-b30ed328ce65"
    ruled = apply(pool, core.genesis(pool), add_rules=[rule("r", "severity", "high")])
    disputed = apply(pool, ruled, judgements=[Judgement(item=key, decision="in")])
    reverse = core.compare(pool, disputed, ruled)
    assert [(f.before.by, f.after.by) for f in reverse.flips if f.key == key] == [("judgement", "rule:r")]
    assert reverse.claims_in[0] == reverse.claims_in[1] + 1
