"""The pure core of the workbench. No I/O, no clock, no randomness.

The dataset is a function: `decide(pool, state, item)`. `state` is the fold of the log through
`step`, which is the only function that returns a new State and so the only place the two
invariants are enforced.

Invariant F (no forgetting). For every state S that `step` returns and every item i that has a
judgement and exists in the pool, `decide(pool, S, i)` has the decision and edits of the latest
judgement on i (an edit to the value the item already has is no edit), and that judgement replaced
an earlier one only if its `revises` names the earlier entry. A kept claim also keeps its unjudged
example out of reach of a rule on examples, and counts as an exception to that rule. For every item, `decide` differs between S and the state before it only if the item is in
`preview(change).flips`.

Invariant B (no bloat). Every state has at most MAX_RULES rules. Each rule is a conjunction of at
most MAX_TERMS facet terms, names no item, and flipped at least one unjudged item when it was
added. No rule is implied by another rule with the same effect. Every rule has
`exceptions <= confirms // EXCEPTION_RATIO`, or the state is contested. A keep that corrects a tag a
rule reads, so that the item no longer matches it, is no exception to that rule. A tag the rule itself sets
does not count. A correction never takes a confirm away. `_agrees` is the only place a judgement is read
against a rule. A contested state accepts only judgements and changes that end the contest, and it refuses
export.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import combinations, product
from math import sqrt
from statistics import NormalDist
from typing import Callable, Collection, Iterator, Mapping, Sequence

from evalminer.cases import Admitted
from evalminer.workbench.model import (
    EXCEPTION_RATIO,
    MAX_RULES,
    MAX_TERMS,
    TRUST_TARGET,
    Batch,
    Card,
    Change,
    Chip,
    Contest,
    Decision,
    Diff,
    Entry,
    Flip,
    Handoff,
    Health,
    Item,
    ItemKey,
    ItemKind,
    Judged,
    Judgement,
    Lane,
    Mined,
    OneOffs,
    Outcome,
    Page,
    Part,
    Policy,
    Pool,
    Proposal,
    Refusal,
    Refused,
    Request,
    Row,
    Rule,
    RuleException,
    RuleView,
    Ruling,
    Sample,
    Term,
)


@dataclass(frozen=True)
class State:
    """Built only by `genesis` and `step`. Never serialized."""

    seq: int
    version: int
    digest: str
    """Hash of the in-set items and their edits. The version counts changes of this digest."""
    fingerprint: str
    judgements: Mapping[ItemKey, tuple[Judgement, Entry]]
    """Latest per item, orphans included."""
    rules: tuple[Rule, ...]
    rule_entries: Mapping[str, Entry]
    """rule id -> the entry that added it."""
    requests: tuple[Request, ...]
    contested: tuple[str, ...]
    rules_changed_at: int
    """seq of the last entry that changed the rule set. Spot judgements after it feed trust."""
    audit: tuple[ItemKey, ...] = ()
    """New items and fulfilled rulings since the most recent rebase."""


Pools = Callable[[str], Pool]
"""fingerprint -> pool, for rebase and for replaying old entries."""
Judgements = Mapping[ItemKey, tuple[Judgement, Entry]]


def admitted(pool: Pool, state: State) -> list[Admitted]:
    """In and not waiting, in ledger order. A non-control case with no in claim is out, so Admitted's validator holds."""
    result = []
    outcomes = _outcomes(pool, state)
    for item in pool.items.values():
        if item.kind != "case" or not _ships(outcomes[item.key]):
            continue
        if not item.case or item.view.input is None:
            raise _refuse("invalid", "Restore the missing offline case before exporting.", item.key)
        claims = []
        for key in _claims(pool, item):
            if _ships(outcomes[key]):
                claim = pool.items[key].claim
                if claim is None:
                    raise _refuse("invalid", "Restore the missing label before exporting.", key)
                changed = claim.model_copy(update=outcomes[key].edits)
                claims.append(type(claim).model_validate(changed.model_dump()))
        result.append(Admitted(case=item.case, claims=tuple(claims)))
    return result


def handoff(pool: Pool, state: State) -> Handoff:
    """Rulings derived from waiting judgements, actor patches, notes."""
    actors = {r.actor: r.actor_kind for r in state.requests if r.kind == "actor" and r.actor and r.actor_kind}
    notes = tuple(r.text for r in state.requests if r.kind == "note")
    rulings = []
    for key, (j, _) in state.judgements.items():
        if key in pool.items and decide(pool, state, key).waiting:
            item = pool.items[key]
            rulings.append(Ruling(item=key, heading=item.view.heading, mined_why=item.mined_why, text=j.text))
    return Handoff(actors=actors, notes=notes, rulings=rulings)


def _hash(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _matches(item: Item, term: Term) -> bool:
    if term.facet == "mentions":
        return any(word in item.words for word in term.values)
    return item.facets.get(term.facet) in term.values


def _applies(item: Item, rule: Rule) -> bool:
    return item.kind == rule.kind and all(_matches(item, term) for term in rule.when)


def _claims(pool: Pool, case: Item) -> tuple[str, ...]:
    if case.claim_keys or case.case and case.case.is_control:
        return case.claim_keys
    return tuple(i.key for i in pool.items.values() if case.key in i.holders)


def _changed(item: Item, edits: Mapping[str, str]) -> dict[str, str]:
    """Setting a field to the value the item already has is no edit."""
    return {k: v for k, v in edits.items() if item.facets.get(k) != v}


def _unjudged(item: Item, rules: Sequence[Rule]) -> Outcome:
    if item.mined == "out":
        return Outcome(decision="out", by="mined")
    matches = [r for r in rules if _applies(item, r)]
    leaving = [r.id for r in matches if r.effect == "out"]
    if leaving:
        return Outcome(decision="out", by="rule:" + min(leaving))
    editing = [r for r in matches if _changed(item, r.edits)]
    if not editing:
        return Outcome(decision="in", by="mined")
    edits = {k: v for rule in editing for k, v in _changed(item, rule.edits).items()}
    return Outcome(decision="in", by="rule:" + min(r.id for r in editing), edits=edits)


def _kept(pool: Pool, latest: Judgements, case: Item) -> list[str]:
    """The claims of an unjudged example that the expert kept. They keep the example out of reach of a case rule."""
    if case.kind != "case" or case.key in latest:
        return []
    return [c for c in _claims(pool, case) if c in latest and latest[c][0].decision == "in"]


def _needs_claim(item: Item) -> bool:
    """A non-control example ships only with a claim. One that could not be loaded is non-control when it has claims."""
    if item.kind != "case":
        return False
    return not item.case.is_control if item.case is not None else bool(item.claim_keys)


def _outcome(pool: Pool, latest: Judgements, rules: Sequence[Rule], key: ItemKey) -> Outcome:
    item = pool.items[key]
    judged = latest[key][0] if key in latest else None
    if judged and judged.decision == "in" and not item.can_include:
        return Outcome(decision="in", edits=_fits(pool, item, judged.edits), by="judgement", waiting=True)
    if judged:
        base = Outcome(decision=judged.decision, edits=_fits(pool, item, judged.edits), by="judgement")
    else:
        base = _unjudged(item, () if _kept(pool, latest, item) else rules)
    if base.decision == "in" and _needs_claim(item):
        if not any(_outcome(pool, latest, rules, c).decision == "in" for c in _claims(pool, item)):
            return Outcome(decision="out", by="empty")
    return base


def decide(pool: Pool, state: State, key: ItemKey) -> Outcome:
    """Judgement, else the matching rules (they agree by F), else mined. The only place precedence lives."""
    return _outcome(pool, state.judgements, state.rules, key)


def _outcomes(pool: Pool, state: State) -> dict[str, Outcome]:
    return {k: decide(pool, state, k) for k in pool.items}


def _ships(outcome: Outcome) -> bool:
    return outcome.decision == "in" and not outcome.waiting


def _shipped(pool: Pool, outcomes: Mapping[str, Outcome]) -> set[str]:
    """The exported set: each example that is in, and each kept claim on at least one of them."""
    cases = {k for k, i in pool.items.items() if i.kind == "case" and _ships(outcomes[k])}
    return cases | {k for k, i in pool.items.items()
                    if i.kind == "claim" and _ships(outcomes[k]) and any(h in cases for h in i.holders)}


def _counts(pool: Pool, shipped: Collection[str]) -> tuple[int, int]:
    cases = sum(pool.items[k].kind == "case" for k in shipped)
    return cases, len(shipped) - cases


def _digest(pool: Pool, state: State) -> str:
    """Hash the contents of the dataset independently of who made each decision."""
    outcomes = _outcomes(pool, state)
    records = []
    for k, case in pool.items.items():
        if case.kind != "case" or not _ships(outcomes[k]):
            continue
        claims = [(c, pool.items[c].claim.model_dump(mode="json"), outcomes[c].edits)
                  for c in _claims(pool, case) if _ships(outcomes[c])]
        records.append((k, case.view.input, case.case.model_dump(mode="json") if case.case else None, claims))
    return _hash(records)


def genesis(pool: Pool) -> State:
    """Version 0: the mined set, no judgements, no rules."""
    state = State(seq=0, version=0, digest="", fingerprint=pool.fingerprint, judgements={}, rules=(),
                  rule_entries={}, requests=(), contested=(), rules_changed_at=0)
    return replace(state, digest=_digest(pool, state))


def _refuse(reason: str, say: str, *keys: str) -> Refused:
    return Refused(Refusal(reason=reason, say=say, items=keys))


def _editable(pool: Pool, item: Item) -> dict[str, tuple[str, ...]]:
    return {f.name: f.values for f in pool.facets[item.kind] if f.editable and f.name in item.facets}


def _fits(pool: Pool, item: Item, edits: Mapping[str, str]) -> dict[str, str]:
    """The corrections this run can apply. A judgement keeps a value a re-mined run stopped offering, unapplied."""
    offered = _editable(pool, item)
    return {k: v for k, v in _changed(item, edits).items() if v in offered.get(k, ())}


def _unapplied(pool: Pool, state: State, key: str) -> frozenset[str]:
    """The fields of a stored correction that this run does not offer, so the dataset leaves them as mined."""
    if key not in pool.items or key not in state.judgements:
        return frozenset()
    item, j = pool.items[key], state.judgements[key][0]
    if j.decision != "in":
        return frozenset()
    return frozenset(_changed(item, j.edits)) - frozenset(_fits(pool, item, j.edits))


def _lost(pool: Pool, state: State, key: str) -> bool:
    return bool(_unapplied(pool, state, key))


def _judged_on(entry: Entry) -> str:
    """The run a judgement was made against. A change that moves to a new run is read against that run."""
    return entry.change.rebase or entry.fingerprint


def _validate_edits(pool: Pool, kind: ItemKind, edits: dict[str, str]) -> None:
    allowed = {f.name: f.values for f in pool.facets[kind] if f.editable and kind == "claim"}
    for field, value in edits.items():
        if value not in allowed.get(field, ()):
            raise _refuse("invalid", f"Choose a listed value for an editable field instead of {field}.")


def _judgements(pool: Pool, state: State, entry: Entry) -> dict[str, tuple[Judgement, Entry]]:
    latest = dict(state.judgements)
    for j in entry.change.judgements:
        if j.item not in pool.items:
            raise _refuse("unknown_item", "Choose an item from this run.", j.item)
        item = pool.items[j.item]
        old = latest.get(j.item)
        if (old and old[1].seq == entry.seq) or j.revises != (old[1].seq if old else None):
            raise _refuse("revision", "Review the latest judgement and confirm the revision.", j.item)
        if j.edits and (j.decision != "in" or not j.edits.keys() <= _editable(pool, item).keys()):
            raise _refuse("invalid", "Only edit listed fields on an item you keep.", j.item)
        _validate_edits(pool, item.kind, j.edits)
        if any(not _matches(item, t) for t in j.reasons):
            raise _refuse("invalid", "Choose reasons that describe this item.", j.item)
        latest[j.item] = j.model_copy(update={"edits": _changed(item, j.edits)}), entry
    return latest


def _covers(broad: Rule, narrow: Rule) -> bool:
    """Logical subsumption across any pool, including values unseen in this one."""
    if (broad.kind, broad.effect, broad.edits) != (narrow.kind, narrow.effect, narrow.edits):
        return False
    values = {t.facet: set(t.values) for t in narrow.when}
    return all(t.facet in values and values[t.facet] <= set(t.values) for t in broad.when)


def _agrees(pool: Pool, item: Item, j: Judgement, rule: Rule) -> bool | None:
    """Whether a judgement on an item the rule matches sides with the rule. None when it says nothing about it.

    A keep is an exception unless it corrects a tag the rule reads, so that the item is kept as something the
    rule does not match. A tag the rule itself sets does not count, because the judgement's value for it is the
    stance. A correction only ever takes an exception away. A keep that carries the values an edit rule sets
    confirms it whatever else it corrects, so a log that was accepted once is accepted on every replay.
    """
    if j.decision == "out":
        return True if rule.effect == "out" else None
    if rule.effect == "edit" and all(j.edits.get(k, item.facets.get(k)) == v for k, v in rule.edits.items()):
        return True
    kept_as = {k: v for k, v in _fits(pool, item, j.edits).items() if k not in rule.edits}
    if kept_as and not _applies(item.model_copy(update={"facets": {**item.facets, **kept_as}}), rule):
        return None
    return False


def _support(pool: Pool, latest: Judgements, rules: Sequence[Rule], rule: Rule) -> tuple[int, list[str]]:
    """Confirms and exceptions of `rule` within the policy `rules`.

    A kept example that ends empty is an exception to each claim rule that leaves out one of its unjudged claims.
    """
    confirms, exceptions = 0, []
    for key, (j, _) in latest.items():
        if key in pool.items and _applies(pool.items[key], rule):
            stance = _agrees(pool, pool.items[key], j, rule)
            if stance:
                confirms += 1
            elif stance is False:
                exceptions.append(key)
    if rule.kind == "case" and rule.effect == "out":
        for item in pool.items.values():
            if _applies(item, rule):
                exceptions.extend(_kept(pool, latest, item))
    if rule.kind == "claim" and rule.effect == "out":
        active = rules if rule in rules else (*rules, rule)
        for key, (j, _) in latest.items():
            case = pool.items.get(key)
            if case and j.decision == "in" and _needs_claim(case) and any(
                c not in latest and pool.items[c].mined == "in" and _applies(pool.items[c], rule)
                for c in _claims(pool, case)
            ) and _outcome(pool, latest, active, key).by == "empty":
                exceptions.append(key)
    return confirms, list(dict.fromkeys(exceptions))


def _check_rule(pool: Pool, rule: Rule) -> None:
    if not rule.id or len(set(t.facet for t in rule.when)) != len(rule.when):
        raise _refuse("invalid", "Give the rule an id and use each facet once.")
    allowed = {f.name: f.values for f in pool.facets[rule.kind]}
    for term in rule.when:
        if term.facet == "mentions":
            valid = all(re.fullmatch(r"\w+", v) and v == v.lower() for v in term.values)
        else:
            valid = set(term.values) <= set(allowed.get(term.facet, ()))
        if not valid:
            raise _refuse("invalid", f"Choose a listed value for {term.facet}.")
    if (rule.effect == "edit") != bool(rule.edits):
        raise _refuse("invalid", "Set at least one editable field for an edit and none for a removal.")
    _validate_edits(pool, rule.kind, rule.edits)


def _clash(pool: Pool, rules: Sequence[Rule]) -> None:
    for a, b in combinations((r for r in rules if r.edits), 2):
        if any(k in b.edits and b.edits[k] != v for k, v in a.edits.items()):
            overlap = [i.key for i in pool.items.values() if _applies(i, a) and _applies(i, b)]
            if overlap:
                raise _refuse("clash", f"Narrow or retire {a.id} before setting a different value.", *overlap)


def _has_effect(pool: Pool, state: State, latest: Judgements, active: Sequence[Rule], rule: Rule) -> bool:
    """An added rule must contribute to the final outcome of an unjudged item that actually flips."""
    others = [r for r in active if r != rule]
    for item in pool.items.values():
        if item.key in latest or item.mined == "out" or not _applies(item, rule):
            continue
        without = _outcome(pool, latest, others, item.key)
        after = _outcome(pool, latest, active, item.key)
        if (without.decision, without.edits) != (after.decision, after.edits):
            if after != decide(pool, state, item.key):
                return True
    return False


def _rules(pool: Pool, state: State, entry: Entry, latest: Judgements) -> tuple[tuple[Rule, ...], tuple[str, ...]]:
    """Check the whole proposed policy, including evidence supplied in the same entry."""
    change = entry.change
    if not set(change.retire_rules) <= state.rule_entries.keys():
        raise _refuse("no_effect", "Choose a rule that is still active.")
    active = [r for r in state.rules if r.id not in change.retire_rules]
    if change.rebase:
        for rule in active:
            for field, value in rule.edits.items():
                if any(_applies(i, rule) and value not in _editable(pool, i).get(field, ()) for i in pool.items.values()):
                    raise _refuse("invalid", f"Retire this rule first, then apply the new run: “{_say(pool, rule)}”. "
                                             f"The new run does not offer {value} for {_label(pool, rule.kind, field)}.")
    for rule in change.add_rules:
        _check_rule(pool, rule)
        if rule.id in change.retire_rules or any(r.id == rule.id and r != rule for r in active):
            raise _refuse("invalid", "Use a fresh id for the changed rule.")
        if any(_covers(r, rule) for r in active):
            raise _refuse("no_effect", "This rule is already covered. Choose a broader rule.")
        only = [i.key for i in pool.items.values() if _applies(i, rule)][:2]
        if len(only) < 2:
            raise _refuse("no_effect", "This rule matches one item. Judge that item instead.", *only)
        active = [r for r in active if not _covers(rule, r)]
        active.append(rule)
    if len(active) > MAX_RULES:
        raise _refuse("budget", f"Merge or retire a rule to stay within {MAX_RULES} rules.")
    _clash(pool, active)
    contested = []
    for rule in active:
        confirms, exceptions = _support(pool, latest, active, rule)
        added = rule in change.add_rules
        if len(exceptions) > confirms // EXCEPTION_RATIO:
            if added:
                raise _refuse("born_contested",
                              f"This rule disagrees with {len(exceptions)} of {confirms + len(exceptions)} "
                              "judgements. Narrow it or revise those judgements.", *exceptions)
            contested.append(rule.id)
        if added and not _has_effect(pool, state, latest, active, rule):
            raise _refuse("no_effect", "Choose a rule that changes at least one unjudged item.")
    if change.export and (state.contested or contested):
        raise _refuse("contested", "Resolve the disputed rules before exporting.")
    if state.contested and contested and (change.add_rules or change.retire_rules or change.requests or change.rebase):
        raise _refuse("contested", "Judge more items or resolve the disputed rules first.")
    return tuple(active), tuple(contested)


def _fulfilled(old: Pool, before: State, new: Pool, after: State) -> dict[str, str]:
    """Map an earlier waiting key to the included case or labelled claim that fulfills it."""
    resolved = {}
    for key, item in new.items.items():
        if not _ships(decide(new, after, key)):
            continue
        resolved[key] = key
        if item.claim and any(_ships(decide(new, after, h)) for h in item.holders):
            for draft in item.claim.cites:
                resolved[f"draft:{item.episode_id}/{draft}"] = key
    return {k: resolved[k] for k in before.judgements
            if k in old.items and k in resolved and decide(old, before, k).waiting}


def step(pools: Pools, state: State, entry: Entry) -> State:
    """The only function that returns a new State. Raises Refused. Enforces invariants F and B."""
    change = entry.change
    if change.base != state.seq or entry.seq != state.seq + 1 or entry.on_version != state.version:
        raise _refuse("stale", "Refresh the workbench and review this change again.")
    if not change.id:
        raise _refuse("invalid", "Supply a change id.")
    if not (change.judgements or change.requests or change.add_rules or change.retire_rules or change.export
            or change.rebase):
        raise _refuse("no_effect", "Choose a change to make.")
    old = pool = pools(state.fingerprint)
    if change.rebase is not None:
        if change.rebase == state.fingerprint:
            raise _refuse("no_effect", "This run is already current.")
        try:
            pool = pools(change.rebase)
        except (KeyError, FileNotFoundError):
            raise _refuse("invalid", "Open the new run before rebasing.") from None
        if pool.fingerprint != change.rebase:
            raise _refuse("invalid", "Choose the new run fingerprint.")
    for req in change.requests:
        if req.about is not None and req.about not in pool.items:
            raise _refuse("unknown_item", "Choose an item from this run.", req.about)
        if req.kind == "actor" and not (req.actor and req.actor_kind):
            raise _refuse("invalid", "Select an actor and the kind it should have.")
    latest = _judgements(pool, state, entry)
    try:
        rules, contested = _rules(pool, state, entry, latest)
    except Refused as error:
        ways = _remedies(pool, state, change, error.refusal)
        raise Refused(error.refusal.model_copy(update={"ways_out": ways})) from None
    entries = {r.id: state.rule_entries.get(r.id, entry) for r in rules}
    after = replace(
        state, seq=entry.seq, fingerprint=pool.fingerprint, judgements=latest, rules=rules, rule_entries=entries,
        requests=state.requests + change.requests, contested=contested,
        rules_changed_at=entry.seq if rules != state.rules else state.rules_changed_at,
    )
    if change.rebase:
        met = _fulfilled(old, state, pool, after)
        rewritten = (k for k in latest if k in old.items and k in pool.items
                     and (old.items[k].claim, old.items[k].view) != (pool.items[k].claim, pool.items[k].view))
        open_audit = (k for k in state.audit if k in pool.items and (k not in latest or (
            latest[k][1].seq != entry.seq and _judged_on(latest[k][1]) != old.fingerprint)))
        set_aside = (k for k in latest if _lost(pool, after, k))
        audit = dict.fromkeys([*met.values(), *(k for k in pool.items if k not in old.items), *rewritten, *set_aside,
                               *open_audit])
        after = replace(after, audit=tuple(audit))
    if change.export:
        admitted(pool, after)
    digest = _digest(pool, after)
    return replace(after, version=state.version + (digest != state.digest), digest=digest)


def _in_set(pool: Pool, state: State, item: Item, outcome: Outcome) -> bool:
    """Whether the item is exported: an example that is in, or a kept claim on at least one such example."""
    if not _ships(outcome):
        return False
    if item.kind == "claim":
        return any(_ships(decide(pool, state, h)) for h in item.holders)
    return item.kind == "case"


def _row(pool: Pool, state: State, key: str) -> Row:
    item = pool.items[key]
    outcome = decide(pool, state, key)
    return Row(key=key, kind=item.kind, heading=item.view.heading, outcome=outcome,
               facets=_listed(pool, item), card=item.card, ships=_in_set(pool, state, item, outcome))


def _exceptions(pool: Pool, state: State, rule: Rule) -> tuple[RuleException, ...]:
    result = []
    for key in _support(pool, state.judgements, state.rules, rule)[1]:
        j, entry = state.judgements[key]
        stands = (pool.items[key].kind, rule.kind) != ("case", "claim")
        result.append(RuleException(row=_row(pool, state, key), rule=rule.id, stands=stands, judged=j, seq=entry.seq,
                                    on_version=entry.on_version, at=entry.at, reviewer=entry.reviewer))
    return tuple(result)


def compare(pool: Pool, before: State, after: State) -> Diff:
    """Every item whose outcome differs between two states of one pool."""
    return compare_pools(pool, before, pool, after)


def _content(outcome: Outcome) -> tuple[Decision, dict[str, str], bool]:
    """What an outcome means for the dataset, apart from who decided it. A proposal counts only these changes."""
    return outcome.decision, outcome.edits, outcome.waiting


def _mined(item: Item) -> tuple[object, ...]:
    """What the miner gave for an item that reaches the export, and which examples and claims it is listed with."""
    claim = item.claim.model_dump(mode="json") if item.claim else None
    case = item.case.model_dump(mode="json") if item.case else None
    return claim, case, item.view.input, item.holders, item.claim_keys


def compare_pools(old: Pool, before: State, pool: Pool, after: State) -> Diff:
    """Compare saved versions. An item absent from one pool is outside that mined set."""
    rebased = old.fingerprint != pool.fingerprint
    a, b = _outcomes(old, before), _outcomes(pool, after)
    left, right = _shipped(old, a), _shipped(pool, b)
    absent = Outcome(decision="out", by="mined")
    flips = tuple(Flip(key=k, heading=i.view.heading, before=a.get(k, absent), after=b.get(k, absent),
                       ships=(k in left, k in right))
                  for k, i in (old.items | pool.items).items()
                  if (a.get(k, absent), k in left) != (b.get(k, absent), k in right))
    cases, claims = _counts(old, left)
    new_cases, new_claims = _counts(pool, right)
    known = set() if rebased else {(r.id, k) for r in before.rules if r in after.rules
                                   for k in _support(old, before.judgements, before.rules, r)[1]}
    exceptions = tuple(e for r in after.rules for e in _exceptions(pool, after, r)
                       if (r.id, e.row.key) not in known
                       or before.judgements.get(e.row.key) != after.judgements[e.row.key])
    set_aside = tuple(_row(pool, after, k) for k in after.judgements
                      if rebased and _unapplied(pool, after, k) - _unapplied(old, before, k))
    rewritten = tuple(_row(pool, after, k) for k, i in pool.items.items()
                      if rebased and k in old.items and (k in left or k in right)
                      and _mined(old.items[k]) != _mined(i))
    orphans = tuple(_row(old, before, k) for k in before.judgements if k in old.items and k not in pool.items)
    met = tuple(_row(old, before, k) for k in _fulfilled(old, before, pool, after)) if rebased else ()
    dropped = tuple(r.id for r in before.rules if r.id not in after.rule_entries
                    and any(_covers(other, r) for other in after.rules))
    return Diff(base=before.seq, flips=flips, cases_in=(cases, new_cases), claims_in=(claims, new_claims),
                exceptions=exceptions, dropped_rules=dropped, orphans=orphans, edits_dropped=set_aside,
                rewritten=rewritten, rebase=pool.fingerprint if rebased else None, rulings_met=met)


def _trial(state: State, change: Change) -> Entry:
    return Entry(seq=state.seq + 1, at=datetime(1970, 1, 1, tzinfo=UTC), reviewer="", on_version=state.version,
                 lane="direct", change=change, prev="")


def preview(pools: Pools, state: State, change: Change, entry: Entry | None = None) -> Diff:
    """`step` without the append. `flips` holds every item whose Outcome or place in the exported set differs.
    A refusal is in `Diff.refused`.

    `entry` is the stamp the commit would carry. With the same stamp the preview equals the committed diff.
    """
    pool = pools(state.fingerprint)
    entry = entry or _trial(state, change)
    try:
        after = step(pools, state, entry)
    except Refused as error:
        try:
            target = pools(change.rebase) if change.rebase else pool
        except (KeyError, FileNotFoundError):
            target = pool
        try:
            judged = replace(state, judgements=_judgements(target, state, entry))
        except Refused:
            judged = state
        kept = [r for r in judged.rules if r.id not in change.retire_rules and r not in change.add_rules]
        proposed = replace(judged, rules=(*kept, *change.add_rules))
        exceptions = tuple(e for rule in change.add_rules for e in _exceptions(target, proposed, rule))
        return compare(pool, state, state).model_copy(update={"refused": error.refusal, "exceptions": exceptions})
    return compare_pools(pool, state, pools(after.fingerprint), after)


def _rule(kind: ItemKind, terms: Sequence[Term], edits: dict[str, str], because: str) -> Rule:
    when = tuple(sorted(terms, key=lambda t: t.facet))
    effect = "edit" if edits else "out"
    name = _hash((kind, [t.model_dump() for t in when], effect, edits))[:10]
    return Rule(id="r-" + name, kind=kind, when=when, effect=effect, edits=edits, because=because)


def _label(pool: Pool, kind: ItemKind, field: str) -> str:
    return next((f.label for f in pool.facets[kind] if f.name == field), field)


def _phrase(pool: Pool, kind: ItemKind, term: Term) -> str:
    if term.facet == "mentions":
        return "mentions " + " or ".join(term.values)
    label = _label(pool, kind, term.facet)
    known = next((f.values for f in pool.facets[kind] if f.name == term.facet), ())
    rest = [v for v in known if v not in term.values]
    if rest and len(rest) < len(term.values):
        return f"{label} is not " + " or ".join(rest)
    return f"{label} is " + " or ".join(term.values)


def _say(pool: Pool, rule: Rule) -> str:
    noun = {"case": "example", "draft": "left-out candidate", "claim": "claim"}[rule.kind]
    if rule.kind == "claim":
        noun = next((i.claim.kind for i in pool.items.values() if i.claim), noun)
    action = "Leave out"
    if rule.edits:
        fields = " and ".join(f"{_label(pool, rule.kind, k)} to {v}" for k, v in rule.edits.items())
        action = f"Set {fields} on"
    condition = " and ".join(_phrase(pool, rule.kind, t) for t in rule.when)
    return f"{action} every {noun} where {condition}"


def _order(pool: Pool, key: str) -> bytes:
    return hashlib.sha256((pool.fingerprint + key).encode()).digest()


def _proposal(
    pool: Pool, state: State, say: str, *, add: Sequence[Rule] = (), retire: Sequence[str] = (),
    revise: Sequence[Judgement] = (),
) -> Proposal | None:
    """Measure a remedy or rung through the same acceptance checks as a commit."""
    change = Change(id="", base=state.seq, add_rules=add, retire_rules=retire, judgements=revise)
    name = _hash((pool.fingerprint, change.model_dump(mode="json")))[:20]
    change = change.model_copy(update={"id": "change-" + name})
    trial = _trial(state, change)
    try:
        latest = _judgements(pool, state, trial)
        _rules(pool, state, trial, latest)
    except Refused:
        return None
    diff = preview(lambda _: pool, state, change)
    if diff.refused:
        return None
    moved = [f for f in diff.flips if f.key not in state.judgements
             and (_content(f.before) != _content(f.after) or f.ships[0] != f.ships[1])]
    keys = [f.key for f in moved]
    sample = sorted(keys, key=lambda k: _order(pool, k))[:5]
    return Proposal(
        id="p-" + name, say=say, change=change, flips=len(keys),
        cases_emptied=sum(f.after.by == "empty" and f.before.decision == "in" for f in moved),
        kept_emptied=sum(f.after.by == "empty" and f.before.decision == "in" and f.key in state.judgements
                         for f in diff.flips),
        cases_returned=sum(f.before.by == "empty" and f.after.decision == "in" for f in moved),
        confirms=sum(_support(pool, state.judgements, state.rules, r)[0] for r in add),
        exceptions=diff.exceptions, sample=tuple(_row(pool, state, k) for k in sample),
    )


def _merge(a: Rule, b: Rule) -> Rule | None:
    if (a.kind, a.effect, a.edits) != (b.kind, b.effect, b.edits):
        return None
    left = {t.facet: set(t.values) for t in a.when}
    right = {t.facet: set(t.values) for t in b.when}
    if left.keys() != right.keys() or sum(left[k] != right[k] for k in left) != 1:
        return None
    terms = [Term(facet=k, values=tuple(sorted(left[k] | right[k]))) for k in left]
    return _rule(a.kind, terms, a.edits, " / ".join(filter(None, (a.because, b.because))))


def _subjects(pool: Pool, rule: Rule, key: str) -> list[Item]:
    """The items of the rule's kind that a disagreeing judgement stands for.

    Itself, the examples a kept claim is on, or the claims of a kept example that the rule leaves out.
    """
    item = pool.items[key]
    if item.kind == rule.kind:
        return [item]
    linked = _claims(pool, item) if item.kind == "case" else item.holders
    return [pool.items[k] for k in linked if _applies(pool.items[k], rule)]


def _fixes(pool: Pool, state: State, rule: Rule) -> tuple[Proposal, ...]:
    """Try narrowing the match, explicitly revising the dissenters, or retiring the rule."""
    active = rule.id in state.rule_entries
    retire = (rule.id,) if active else ()
    add = () if active else (rule,)
    conflicts = _support(pool, state.judgements, state.rules, rule)[1]
    ways = []
    used = {t.facet for t in rule.when}
    if conflicts and len(used) < MAX_TERMS:
        reach = [k for k, i in pool.items.items() if k not in state.judgements and _applies(i, rule)]
        narrowed = []
        for facet in pool.facets[rule.kind]:
            if facet.name in used:
                continue
            blocked = {i.facets.get(facet.name) for k in conflicts for i in _subjects(pool, rule, k)}
            allowed = tuple(v for v in facet.values if v not in blocked)
            if not allowed or None in blocked:
                continue
            term = Term(facet=facet.name, values=allowed)
            narrow = _rule(rule.kind, (*rule.when, term), rule.edits, rule.because)
            kept = sum(_applies(pool.items[k], narrow) for k in reach)
            if kept:
                narrowed.append((-kept, len(allowed), narrow))
        for _, _, narrow in sorted(narrowed, key=lambda n: n[:2]):
            option = _proposal(pool, state, "Narrow it. " + _say(pool, narrow), add=(narrow,), retire=retire)
            if option:
                ways.append(option)
                if len(ways) == 2:
                    break
    revisions = []
    for key in conflicts:
        old, entry = state.judgements[key]
        note = "Revised to agree with the rule." + (f" Earlier note: {old.text}" if old.text else "")
        revisions.append(Judgement(item=key, decision="in" if rule.edits else "out", revises=entry.seq,
                                    edits={**old.edits, **rule.edits} if rule.edits else {}, text=note))
    if revisions:
        noun = "judgement" if len(revisions) == 1 else "judgements"
        say = f"Revise {len(revisions)} earlier {noun} to agree with this rule"
        option = _proposal(pool, state, say, add=add, revise=revisions)
        if not option and not active:
            option = _proposal(pool, state, "Revise the earlier judgements only", revise=revisions)
        if option:
            ways.append(option.model_copy(update={"revises": _exceptions(pool, state, rule)}))
    if active:
        ways.append(_proposal(pool, state, "Retire this rule", retire=retire))
    return tuple(w for w in ways if w)


def _remedies(pool: Pool, state: State, change: Change, refusal: Refusal) -> tuple[Proposal, ...]:
    """What the expert can do instead of a refused change.

    A way out is a change to this run. A change that moves to another run gets none: `pool` is then the other
    run's pool, and a way out worked out there would not apply here. A way out for a refused rule stands in for a
    change that adds one rule, so a change that adds several gets none. It is worked out against what is
    committed, and it leaves out the judgements the refused change carried.
    """
    if change.rebase is not None:
        return ()
    if refusal.reason == "budget":
        ways = []
        for a, b in combinations(state.rules, 2):
            merged = _merge(a, b)
            if merged:
                option = _proposal(pool, state, "Merge rules. " + _say(pool, merged),
                                   add=(merged,), retire=(a.id, b.id))
                if option:
                    ways.append(option)
                    if len(ways) == 4:
                        break
        return tuple(ways[:4])
    if refusal.reason == "born_contested" and len(change.add_rules) == 1:
        return _fixes(pool, state, change.add_rules[0])
    if refusal.reason == "contested":
        ways = tuple(w for r in state.rules if r.id in state.contested for w in _fixes(pool, state, r))
        if not ways and state.contested:
            option = _proposal(pool, state, "Retire the disputed rules", retire=state.contested)
            return (option,) if option else ()
        return ways
    return ()


def _listed(pool: Pool, item: Item) -> dict[str, str]:
    """The item's values for the facets this pool lists. An item also keeps values of facets with one value here."""
    names = {f.name for f in pool.facets[item.kind]}
    return {f: v for f, v in item.facets.items() if f in names}


def _terms(pool: Pool, item: Item) -> list[Term]:
    return [Term(facet=f, values=(v,)) for f, v in _listed(pool, item).items()]


_STOP = frozenset(
    "about after again all also am an and any are as at be because been before being both but by can could did do "
    "does doing done down each every for from had has have having he her here him his how if in into is it its just "
    "like me more most must my no nor not now of off on one only or other our out over same she should so some such "
    "than that the their them then there these they this those to too under until up us very was we were what when "
    "where which while who why will with would you your".split()
)
_BLANK = frozenset({"yes", "none", "other", "set", "true", "false"})
_ALSO = {"agent": {"bot", "bots", "automation", "automated"}, "person": {"human", "humans", "people"},
         "system": {"ci", "machine", "pipeline"}}
_RUNGS = 4
_PER_STEP = {0: _RUNGS, 1: 2, 2: 2, 3: 2}


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[^\W_]+", text.lower()) if len(w) > 1 and w not in _STOP}


def _seed_terms(
    pool: Pool, item: Item, j: Judgement, hints: Sequence[Term],
) -> tuple[list[Term], list[Term], list[Term]]:
    """The terms a rule may use for this item, the chips the expert picked, and the terms their note points at."""
    words = _tokens(j.text)
    terms = _terms(pool, item)
    chips = [t for t in dict.fromkeys((*hints, *j.reasons)) if _matches(item, t)]
    by_value, by_label = [], []
    for term in terms:
        value = term.values[0]
        if words & ((_tokens(value) | _ALSO.get(value, set())) - _BLANK):
            by_value.append(term)
        elif words & _tokens(_label(pool, item.kind, term.facet)):
            by_label.append(term)
    peers = [set(i.words) for i in pool.items.values() if i.kind == item.kind]
    rare = [w for w in sorted(words.intersection(item.words))
            if len(w) > 3 and 4 * sum(w in other for other in peers) <= len(peers)]
    mentions = [Term(facet="mentions", values=(w,)) for w in rare]
    said = [t for t in (*by_value, *mentions, *by_label) if t not in chips]
    return list(dict.fromkeys((*terms, *mentions, *chips))), chips, said


def _conjunctions(terms: Sequence[Term]) -> Iterator[tuple[Term, ...]]:
    """Choose at most one term per facet, even when the note mentions many words."""
    groups = defaultdict(list)
    for term in terms:
        groups[term.facet].append(term)
    for size in range(1, MAX_TERMS + 1):
        for selected in combinations(groups.values(), size):
            yield from product(*selected)


def _step(when: Sequence[Term], chips: Sequence[Term], said: Sequence[Term]) -> int | None:
    """Where a rule sits on the ladder for one judgement, or None when nothing the expert said supports it.

    0 is what the expert said. 1 and 2 are one term narrower. 3 is broader. With no chips the note stands in
    for them, and with neither the ladder offers one reason at a time.
    """
    picked = sum(t in chips for t in when)
    heard = sum(t in said for t in when)
    extra = len(when) - picked - heard
    if chips:
        if picked < len(chips):
            return 3 if picked == len(when) else None
        if len(when) == picked:
            return 0
        return 1 if (heard, extra) == (1, 0) else 2 if (heard, extra) == (0, 1) else None
    if said:
        if extra:
            return 2 if (heard, extra) == (1, 1) else None
        return 0 if heard == 1 else 1 if heard == 2 else None
    return 0 if len(when) == 1 else None


def _affected(
    pool: Pool, state: State, outcomes: Mapping[str, Outcome], rule: Rule, matches: set[str],
) -> frozenset[str]:
    """Include the unjudged holders that lose their last claim when ranking the ladder."""
    changed = {k for k in matches if k not in state.judgements and outcomes[k].decision == "in"
               and not _kept(pool, state.judgements, pool.items[k])
               and (not rule.edits or any(outcomes[k].edits.get(f, pool.items[k].facets.get(f)) != v
                                          for f, v in rule.edits.items()))}
    if rule.kind == "claim" and rule.effect == "out":
        holders = {h for k in changed for h in pool.items[k].holders}
        for holder in holders - state.judgements.keys():
            if all(c in changed or outcomes[c].decision == "out" for c in _claims(pool, pool.items[holder])):
                changed.add(holder)
    return frozenset(changed)


def _candidates(
    pool: Pool, state: State, seeds: Sequence[str], hints: Sequence[Term], tidy: bool,
) -> list[tuple[int, int, Rule]]:
    """Score conjunctions by intersecting their match sets. Returns (ladder step, items changed, rule), best first."""
    index = defaultdict(set)
    outcomes = _outcomes(pool, state)
    for key, item in pool.items.items():
        for term in _terms(pool, item):
            index[item.kind, term].add(key)
    best = {}
    seen = set()
    for key in seeds:
        if key not in state.judgements or key not in pool.items:
            continue
        j, _ = state.judgements[key]
        item = pool.items[key]
        edits = _fits(pool, item, j.edits) if j.decision == "in" else {}
        if j.decision == "in" and not edits:
            continue
        terms, chips, said = _seed_terms(pool, item, j, hints)
        for term in terms:
            if (item.kind, term) not in index:
                index[item.kind, term] = {i.key for i in pool.items.values() if i.kind == item.kind and _matches(i, term)}
        for when in _conjunctions(terms):
            step = 0 if tidy else _step(when, chips, said)
            signature = (item.kind, when, tuple(sorted(edits.items())))
            if step is None or signature in seen:
                continue
            seen.add(signature)
            matches = set.intersection(*(index[item.kind, t] for t in when))
            if matches <= state.judgements.keys():
                continue
            rule = _rule(item.kind, when, edits, j.text)
            if any(any(name in r.edits and r.edits[name] != v for name, v in edits.items())
                   and any(_applies(pool.items[k], r) for k in matches) for r in state.rules):
                continue
            stances = {k: _agrees(pool, pool.items[k], state.judgements[k][0], rule)
                       for k in matches & state.judgements.keys()}
            yes, no = sum(s is True for s in stances.values()), sum(s is False for s in stances.values())
            if no > yes // EXCEPTION_RATIO or (tidy and sum(stances.get(k) is True for k in set(seeds)) < 3):
                continue
            flips = _affected(pool, state, outcomes, rule, matches)
            rank = (step, no, -yes, len(when), len(flips), rule.id)
            if flips and (flips not in best or rank < best[flips][0]):
                best[flips] = (rank, rule)
    return [(rank[0], len(flips), rule) for flips, (rank, rule) in sorted(best.items(), key=lambda b: b[1][0])]


def suggest(pool: Pool, state: State, seeds: Sequence[ItemKey], hints: Sequence[Term] = ()) -> list[Proposal]:
    """Rungs by blast radius. Each would pass `step`. One seed: a new judgement. Many: tidy-up of special cases.

    The ladder starts from what the expert said (the chips, else the words of the note that name a facet value),
    then adds narrower steps near half of that reach, then broader ones. It never invents a reason from filler
    words. With nothing said it offers one reason at a time, smallest reach first.
    """
    if not seeds or state.contested:
        return []
    tidy = len(seeds) > 1
    found = _candidates(pool, state, seeds, hints, tidy=tidy)
    said = next((size for step, size, _ in found if step == 0), 0)
    found.sort(key=lambda c: (c[0], abs(2 * c[1] - said) if c[0] in (1, 2) else 0))
    proposals, taken = [], Counter()
    for step, _, rule in found:
        if len(proposals) == _RUNGS:
            break
        if taken[step] == _PER_STEP[step]:
            continue
        option = _proposal(pool, state, _say(pool, rule), add=(rule,))
        # A tidy rule makes no exception of any kind: no judgement that disagrees with it, and no kept example
        # that it would empty. The proposal lists both.
        if option and not (tidy and option.exceptions):
            proposals.append(option)
            taken[step] += 1
    return sorted(proposals, key=lambda p: p.flips)


def _part(pool: Pool, state: State, item: Item) -> Part:
    judged = None
    if item.key in state.judgements:
        j, e = state.judgements[item.key]
        judged = Judged(judgement=j, seq=e.seq, on_version=e.on_version, reviewer=e.reviewer, at=e.at)
    outcome = decide(pool, state, item.key)
    editable = _editable(pool, item)
    fields = {f: outcome.edits.get(f, item.facets[f]) for f in editable}
    return Part(key=item.key, kind=item.kind, outcome=outcome, view=item.view, can_include=item.can_include,
                ships=_in_set(pool, state, item, outcome),
                mined=Mined(decision=item.mined, why=item.mined_why), judged=judged, fields=fields, editable=editable,
                chips=tuple(Chip(term=t, say=_phrase(pool, item.kind, t)) for t in _terms(pool, item)))


def card(pool: Pool, state: State, key: ItemKey, lane: Lane = "direct", why: str = "") -> Card:
    """The card that shows `key` (a case key, or any item on it), with outcomes, judgements and reason chips."""
    root = pool.items[pool.items[key].card]
    keys = [root.key]
    if root.kind == "case":
        keys.extend(_claims(pool, root))
        keys.extend(i.key for i in pool.items.values() if i.kind == "draft" and i.card == root.key)
    return Card(key=root.key, lane=lane, why=why, title=root.view.heading, input=root.view.input,
                url=root.view.links[0] if root.view.links else None,
                parts=tuple(_part(pool, state, pool.items[k]) for k in keys))


def browse(
    pool: Pool,
    state: State,
    *,
    kind: ItemKind | None = None,
    decision: Decision | None = None,
    by: str | None = None,
    waiting: bool | None = None,
    where: Sequence[Term] = (),
    q: str = "",
    offset: int = 0,
    limit: int = 50,
) -> Page:
    """Rows of the pool at this state, filtered. Stable order: by card, then by key."""
    keys = []
    for item in pool.items.values():
        if (kind and item.kind != kind) or not all(_matches(item, term) for term in where):
            continue
        outcome = decide(pool, state, item.key)
        if (decision and decision != outcome.decision) or (by and by != outcome.by.split(":")[0]):
            continue
        if waiting is not None and waiting != outcome.waiting:
            continue
        view = item.view
        if q and not any(q.casefold() in t.casefold() for t in (
            view.heading, *view.texts.values(), view.input or "", *(r.body for r in view.thread)
        )):
            continue
        keys.append(item.key)
    keys.sort(key=lambda k: (pool.items[k].card, k))
    return Page(total=len(keys), rows=tuple(_row(pool, state, k) for k in keys[offset:offset + limit]))


def _special(pool: Pool, state: State) -> list[str]:
    result = []
    for k, (j, _) in state.judgements.items():
        if k in pool.items:
            if pool.items[k].kind == "case" and decide(pool, state, k).by == "empty":
                continue
            original = _unjudged(pool.items[k], state.rules)
            if (original.decision, original.edits) != (j.decision, _fits(pool, pool.items[k], j.edits)):
                result.append(k)
    return result


def _lower_bound(n: int, yes: int) -> float:
    if not yes:
        return 0.0
    z = NormalDist().inv_cdf(0.9)
    rate = yes / n
    margin = z * sqrt((rate * (1 - rate) + z**2 / (4 * n)) / n)
    return (rate + z**2 / (2 * n) - margin) / (1 + z**2 / n)


def health(pool: Pool, state: State) -> Health:
    """trust = (J + p * U) / N. ready needs trust >= target and no contest."""
    outcomes = _outcomes(pool, state)
    cases, claims = _counts(pool, _shipped(pool, outcomes))
    judged = spots = kept = 0
    for k, item in pool.items.items():
        if item.kind != "case":
            continue
        keys = (k, *_claims(pool, item))
        if not all(key in state.judgements for key in keys):
            continue
        judged += _ships(outcomes[k])
        calls = [state.judgements[key] for key in keys]
        if all(e.lanes.get(j.item, e.lane) == "spot" and e.seq > state.rules_changed_at for j, e in calls):
            spots += 1
            kept += all(j.decision == "in" and not _changed(pool.items[j.item], j.edits) for j, _ in calls)
    leftout = [j for k, (j, e) in state.judgements.items()
               if k in pool.items and pool.items[k].kind == "draft" and e.lanes.get(k, e.lane) == "leftout"]
    trust = (judged + _lower_bound(spots, kept) * (cases - judged)) / cases if cases else 1.0
    return Health(trust=trust, ready=trust >= TRUST_TARGET and not state.contested, cases_in=cases, claims_in=claims,
                  judged=judged, spot=Sample(n=spots, yes=kept),
                  missed=Sample(n=len(leftout), yes=sum(j.decision == "in" for j in leftout)),
                  rules=len(state.rules), contested=len(state.contested), special_cases=len(_special(pool, state)),
                  waiting=sum(o.waiting for o in outcomes.values()), requests=len(state.requests))


def _leftout(pool: Pool, state: State) -> Iterator[Item]:
    """Rotate through reason groups in a stable order, skipping exhausted groups."""
    groups = defaultdict(list)
    last = 0
    previous = None
    for item in pool.items.values():
        if item.mined != "out":
            continue
        groups[item.mined_why].append(item)
        if item.key in state.judgements:
            _, e = state.judgements[item.key]
            if e.lanes.get(item.key, e.lane) == "leftout" and e.seq > last:
                previous, last = item.mined_why, e.seq
    reasons = sorted(groups, key=lambda g: -len(groups[g]))
    start = reasons.index(previous) + 1 if previous is not None else 0
    for reason in reasons[start:] + reasons[:start]:
        yield from (item for item in groups[reason] if item.key not in state.judgements)


def _family(item: Item) -> str:
    return item.case.family_id if item.case else item.episode_id


def next_batch(pool: Pool, state: State, k: int = 5, passed: Collection[str] = ()) -> Batch:
    """Pure in (pool, state, passed): the same cards after a restart. A contested state returns the contest's items first.

    `passed` names cards the reviewer skipped for now. They are not served, except for a contested rule, which
    blocks export until it is settled.
    """
    cards, families = [], set()
    outcomes = _outcomes(pool, state)
    stats = health(pool, state)
    cases = [i for i in pool.items.values() if i.kind == "case" and outcomes[i.key].decision == "in"
             and any(c not in state.judgements for c in (i.key, *_claims(pool, i)))]
    remaining = {_family(i) for i in cases}

    def take(key: str, lane: Lane, why: str, must: bool = False) -> bool:
        root = pool.items[pool.items[key].card]
        family = _family(root)
        if len(cards) >= k or family in families or (root.key in passed and not must):
            return False
        if lane != "spot" and not state.contested and remaining == {family}:
            return False
        families.add(family)
        remaining.discard(family)
        cards.append(card(pool, state, key, lane, why))
        return True

    for rule in state.rules:
        if rule.id in state.contested:
            for key in _support(pool, state.judgements, state.rules, rule)[1]:
                take(key, "audit", "Your judgement disagrees with this rule. " + _say(pool, rule), must=True)

    slots = k - bool(cases)
    for key in state.audit:
        if len(cards) >= min(slots, 2):
            break
        if key not in state.judgements or _judged_on(state.judgements[key][1]) != pool.fingerprint:
            take(key, "audit", "The new run does not offer the correction you made. Judge it again."
                 if _lost(pool, state, key) else "Check the new mining result.")
    for rule in sorted(state.rules, key=lambda r: _support(pool, state.judgements, state.rules, r)[0]):
        for key, outcome in outcomes.items():
            if len(cards) >= min(slots, 2):
                break
            if outcome.by == "rule:" + rule.id:
                take(key, "audit", "Check this rule. " + _say(pool, rule))

    if len(cards) < slots:
        for item in _leftout(pool, state):
            if take(item.key, "leftout", item.mined_why):
                break

    covered = {(i.kind, f, v) for i in pool.items.values() if i.key in state.judgements
               for f, v in _listed(pool, i).items()}

    def gain(item: Item) -> int:
        return len({(pool.items[key].kind, f, v) for key in (item.key, *_claims(pool, item))
                    if outcomes[key].decision == "in" for f, v in _listed(pool, pool.items[key]).items()} - covered)

    if len(cards) < slots:
        for case in sorted(cases, key=gain, reverse=True):
            if gain(case) and take(case.key, "cover", "Review values you have not judged yet."):
                break
    for case in sorted(cases, key=lambda i: _order(pool, i.key)):
        if len(cards) >= k:
            break
        take(case.key, "spot", "Random check of the set.")
    cards.sort(key=lambda c: ("audit", "cover", "spot", "leftout", "direct").index(c.lane))
    return Batch(seq=state.seq, version=state.version, cards=tuple(cards), health=stats)


def policy(pool: Pool, state: State) -> Policy:
    """At most MAX_RULES sentences with evidence, the special cases, tidy-up proposals, waiting items, requests."""
    rules, contests = [], []
    outcomes = _outcomes(pool, state)
    for rule in state.rules:
        added = state.rule_entries[rule.id]
        confirms = _support(pool, state.judgements, state.rules, rule)[0]
        exceptions = _exceptions(pool, state, rule)
        say = _say(pool, rule)
        rules.append(RuleView(rule=rule, say=say, confirms=confirms, exceptions=exceptions,
                              decides=sum(o.by == "rule:" + rule.id for o in outcomes.values()),
                              contested=rule.id in state.contested, added_seq=added.seq, added_by=added.reviewer))
        if rule.id in state.contested:
            contests.append(Contest(rule=rule, say=say, confirms=confirms, exceptions=exceptions,
                                    ways_out=_fixes(pool, state, rule)))
    listed = {e.row.key for shown in rules for e in shown.exceptions}
    groups = defaultdict(list)
    for key in _special(pool, state):
        if key not in listed:
            item = pool.items[key]
            j, _ = state.judgements[key]
            reason = j.text or " and ".join(_phrase(pool, item.kind, t) for t in j.reasons)
            groups[reason or "No reason given"].append(_row(pool, state, key))
    keys = [r.key for rows in groups.values() for r in rows]
    return Policy(rules=rules, contests=contests, requests=state.requests,
                  waiting=tuple(_row(pool, state, k) for k, o in outcomes.items() if o.waiting),
                  one_offs=tuple(OneOffs(reason=g, rows=rows) for g, rows in groups.items()),
                  tidy=suggest(pool, state, keys) if len(keys) >= 3 else ())
