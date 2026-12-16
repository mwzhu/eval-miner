"""A stand-in workbench server for building and checking the page. Every word it serves is invented.

    python tests/workbench/mock_api.py --port 8771 [--rebase] [--delay 0.4]

It serves the static page and answers every API route. Each response is built from the types in
`evalminer.workbench.model` and dumped with `model_dump(mode="json")`, so a shape cannot drift from
the contract. It keeps a small world in memory (judgements, rules, notes), so a commit shows up on
the next read. It is not the core: `core.step` is imitated only far enough to show every state of
the page, and the trust number is made up.

What a commit answers:
- the change id is an idempotency key. The same change again gets the first Receipt. The same id on
  a different change gets 409 `stale`.
- one judgement that leaves a claim out, or edits it, gets a Receipt with a ladder of suggestions.
  A suggestion carries its own change, with an id made from its content.
- a judgement that keeps an item a rule leaves out gets a Receipt with a contest. Its ways out are
  to narrow the rule, to revise the judgements that disagree, or to retire the rule. The revise way
  names the judgements it replaces in `Proposal.revises`.
- a judgement that wants an item the miner cannot include is accepted. The item waits for the miner.
- a rule that disagrees with too many earlier judgements gets 409 `born_contested` with the same
  ways out. No ladder offers such a rule. To see the refusal, open a ladder, keep a claim the
  suggested rule covers from the Dataset screen, then check the suggestion again.
- a rule, a note or an export gets a plain Receipt. An export carries ExportInfo.
- a stale base, a second judgement with no `revises`, or a rule or export while a rule is contested
  gets 409. A body that is not a Change gets 422 {"say": ...}.
- with --rebase the state carries a rebase diff. A change whose `rebase` is the fingerprint in that
  diff clears it. Any other fingerprint gets 409 `invalid`.

A preview answers with the diff of the change, and with `refused` set when a commit would be refused.
`Row.ships` and `Part.ships` say whether the item is exported: a kept claim on an example that is
left out does not ship. `Flip.ships` says it before and after, and a diff lists a claim that leaves or
returns with its example.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from pydantic import BaseModel, ValidationError  # noqa: E402

from evalminer.workbench import model as m  # noqa: E402
from tests.workbench.synth_bank import BANK  # noqa: E402

STATIC = ROOT / "src" / "evalminer" / "workbench" / "static"
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}
JSON = "application/json"
REVIEWER = "dana"
START = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)
RUN = "runs/demo"

FACETS: dict[m.ItemKind, tuple[m.Facet, ...]] = {
    "case": (
        m.Facet(name="status", label="status", values=("admitted", "control", "rejected")),
        m.Facet(name="claims_on_case", label="claims on case", values=("0", "1", "2")),
    ),
    "claim": (
        m.Facet(name="severity", label="severity", values=("critical", "high", "medium", "low"), editable=True),
        m.Facet(name="category", label="category", values=("correctness", "security_safety", "maintainability"), editable=True),
        m.Facet(name="raised_by", label="raised by", values=("person", "agent")),
        m.Facet(name="person_replied", label="a person replied", values=("yes", "no")),
        m.Facet(name="file_type", label="file type", values=("tf", "yaml", "sh", "py")),
        m.Facet(name="top_dir", label="top directory", values=("network", "storage", "db", "k8s", "ci", "iam", "monitor", "app", "dns", "queue")),
    ),
    "draft": (
        m.Facet(name="raised_by", label="raised by", values=("person", "agent")),
        m.Facet(name="file_type", label="file type", values=("tf", "yaml", "sh", "py")),
        m.Facet(name="miner_reason", label="miner reason", values=("no later change could have fixed it", m.OTHER)),
    ),
}
LABEL = {facet.name: facet.label for facets in FACETS.values() for facet in facets}
NARROW_BY = ("raised_by", "person_replied", "file_type", "top_dir")

CASES = {n: "admitted" for n in range(1, 21)} | {3: "control", 11: "control", 17: "control", 14: "rejected"}
CLAIMS = (  # (case, bank entry, raised by, a person replied)
    (1, 0, "person", True), (1, 1, "agent", False),
    (2, 18, "person", True), (2, 17, "agent", True),
    (4, 9, "person", True),
    (5, 16, "agent", False),
    (6, 0, "agent", False), (6, 3, "person", True),
    (7, 1, "agent", False),
    (8, 4, "agent", False), (8, 5, "person", True),
    (9, 6, "agent", False),
    (10, 7, "person", False), (10, 8, "agent", True),
    (12, 10, "agent", True), (12, 11, "person", True),
    (13, 12, "agent", False),
    (15, 13, "person", True), (15, 14, "agent", True),
    (16, 15, "agent", False),
    (18, 19, "person", False),
    (19, 2, "person", True), (19, 13, "agent", False),
    (20, 9, "person", True),
)
DRAFTS = (  # (case, bank entry, the miner's reason, or None for the bank's own)
    (1, 20, None), (4, 21, None), (4, 6, "no later change could have fixed it"),
    (8, 22, None), (12, 23, None), (14, 25, None), (15, 24, None),
    (19, 21, None), (20, 2, "no later change could have fixed it"),
)
BATCH = (  # (case, lane, why), in the order the mock hands cards out
    (1, "spot", "A random check of the set."),
    (2, "audit", "A rule left out part of this example. Check that the rule got it right."),
    (3, "spot", "A random check of the set."),
    (4, "leftout", "The miner left out a candidate here. Check that it was right to."),
    (5, "cover", "Nobody has judged a claim where file type is py yet."),
    *((n, "spot", "A random check of the set.") for n in range(6, 21)),
)
INPUT = """Review change {number} at revision e{n}s0.
Revision time: 2026-03-0{day}T09:00:00+00:00

Files in this change: {units}, README.md

--- {unit}
+ first version of {unit}
+ module "service" {{ source = "git::ssh://git.example.test/platform/terraform-modules.git//modules/service?ref=service-1.4.{n}" }}
--- README.md
+ wording
"""
HUNK = '@@ -10,6 +10,9 @@ resource "example" "main" {{\n   name = "{unit}"\n+  # first version of {unit}\n+  enabled = true\n }}'

ITEMS: dict[str, m.Item] = {}


def episode(n: int) -> str:
    return f"acme--infra--{1000 + n}"


def case_key(n: int) -> str:
    return f"case:{episode(n)}--e{n}s0"


def claim_key(n: int, entry: int) -> str:
    return f"claim:{episode(n)}/f-{hashlib.sha256(f'{n}/{entry}'.encode()).hexdigest()[:12]}"


def draft_key(n: int, entry: int) -> str:
    return f"draft:{episode(n)}/t-{n}-{entry}"


def thread(n: int, entry: int, raised_by: str, replied: bool) -> tuple[m.Remark, ...]:
    bank = BANK[entry]
    at = datetime(2026, 3, 1, 9, 10, tzinfo=timezone.utc) + timedelta(hours=n, minutes=entry)
    url = f"https://example.test/change/{1000 + n}#thread-{entry}"
    opener = m.Remark(
        actor="reviewbot" if raised_by == "agent" else "pat", actor_kind=raised_by, at=at, body=bank.body,
        url=url, unit=bank.unit, anchor=f"L{10 + entry}", hunk=HUNK.format(unit=bank.unit),
    )  # fmt: skip
    if not replied:
        return (opener,)
    return (
        opener,
        m.Remark(actor="olivia", actor_kind="person", at=at + timedelta(minutes=25), body="Good catch. Fixed in the next push.", url=url, unit=bank.unit),
        m.Remark(actor="merge-queue", actor_kind="system", at=at + timedelta(minutes=70), body="Thread marked as resolved.", unit=bank.unit),
    )


def build_items() -> None:
    for n, status in CASES.items():
        units = sorted({BANK[entry].unit for case, entry, *_ in CLAIMS if case == n}) or ["README.md"]
        ITEMS[case_key(n)] = m.Item(
            key=case_key(n), kind="case", episode_id=episode(n), card=case_key(n),
            mined="out" if status == "rejected" else "in", mined_why="verify: no claim supported" if status == "rejected" else "",
            can_include=status != "rejected",
            facets={"status": status, "claims_on_case": str(sum(1 for case, *_ in CLAIMS if case == n))},
            view=m.ItemView(
                heading=f"acme/infra change {1000 + n}", links=(f"https://example.test/change/{1000 + n}",),
                input=INPUT.format(number=1000 + n, n=n, day=1 + n % 9, units=", ".join(units), unit=units[0]),
            ),
        )  # fmt: skip
    for n, entry, raised_by, replied in CLAIMS:
        bank = BANK[entry]
        ITEMS[claim_key(n, entry)] = m.Item(
            key=claim_key(n, entry), kind="claim", episode_id=episode(n), card=case_key(n), holders=(case_key(n),),
            mined="in", mined_why="", can_include=True,
            facets={
                "severity": bank.severity, "category": bank.category, "raised_by": raised_by,
                "person_replied": "yes" if replied else "no", "file_type": bank.unit.rsplit(".", 1)[-1], "top_dir": bank.unit.split("/")[0],
            },
            view=m.ItemView(
                heading=bank.title,
                texts={"statement": f"{bank.title}\nTrigger: {bank.trigger}.\nImpact: {bank.impact}.\nFeasible correction: {bank.fix}.", "quote": bank.quote},
                links=(f"https://example.test/change/{1000 + n}#thread-{entry}",), thread=thread(n, entry, raised_by, replied),
            ),
        )  # fmt: skip
    for n, entry, reason in DRAFTS:
        bank = BANK[entry]
        why = reason or bank.drop or ""
        ITEMS[draft_key(n, entry)] = m.Item(
            key=draft_key(n, entry), kind="draft", episode_id=episode(n), card=case_key(n),
            mined="out", mined_why=why, can_include=False,
            facets={"raised_by": "person", "file_type": bank.unit.rsplit(".", 1)[-1], "miner_reason": why if reason else m.OTHER},
            view=m.ItemView(
                heading=f"Comment on {bank.unit}", texts={"comment": bank.body},
                links=(f"https://example.test/change/{1000 + n}#thread-{entry}",), thread=thread(n, entry, "person", False),
            ),
        )  # fmt: skip


def members(card: str, kind: m.ItemKind) -> list[str]:
    return [key for key, item in ITEMS.items() if item.card == card and item.kind == kind]


# ---------------------------------------------------------------- a small imitation of the core

FINGERPRINT = hashlib.sha256(b"the demo run, mined again").hexdigest()
STALE = "Refresh the workbench and review this change again."


def matches(when: tuple[m.Term, ...], item: m.Item) -> bool:
    return all(item.facets.get(term.facet) in term.values for term in when)


def changed(item: m.Item, edits: dict[str, str]) -> dict[str, str]:
    """Setting a field to the value the item already has is no edit."""
    return {name: value for name, value in edits.items() if item.facets.get(name) != value}


def unjudged(item: m.Item, rules: list[m.Rule]) -> m.Outcome:
    if item.mined == "out":
        return m.Outcome(decision="out", by="mined")
    hits = [rule for rule in rules if rule.kind == item.kind and matches(rule.when, item)]
    leaving = [rule.id for rule in hits if rule.effect == "out"]
    if leaving:
        return m.Outcome(decision="out", by=f"rule:{min(leaving)}")
    editing = [rule for rule in hits if changed(item, rule.edits)]
    if not editing:
        return m.Outcome(decision="in", by="mined")
    edits = {name: value for rule in editing for name, value in changed(item, rule.edits).items()}
    return m.Outcome(decision="in", edits=edits, by=f"rule:{min(rule.id for rule in editing)}")


def outcomes(judged: dict[str, m.Judged], rules: list[m.Rule]) -> dict[str, m.Outcome]:
    """The order of `core._outcome`: an item the expert wants that the miner cannot include waits, an
    example with no kept claim is empty, then the judgement, then the rules, then what the miner did."""
    out: dict[str, m.Outcome] = {}

    def decide(key: str) -> m.Outcome:
        if key in out:
            return out[key]
        item = ITEMS[key]
        call = judged[key].judgement if key in judged else None
        needs_claim = item.kind == "case" and item.facets["status"] != "control"
        if call and call.decision == "in" and not item.can_include:
            out[key] = m.Outcome(decision="in", edits=changed(item, call.edits), by="judgement", waiting=True)
        elif needs_claim and not any(decide(claim).decision == "in" for claim in members(key, "claim")):
            out[key] = m.Outcome(decision="out", by="empty")
        elif call:
            out[key] = m.Outcome(decision=call.decision, edits=changed(item, call.edits), by="judgement")
        else:
            out[key] = unjudged(item, rules)
        return out[key]

    return {key: decide(key) for key in ITEMS}


def content(outcome: m.Outcome) -> tuple[str, dict[str, str], bool]:
    """What an outcome means for the dataset, apart from who decided it."""
    return outcome.decision, outcome.edits, outcome.waiting


def ships(outcome: m.Outcome) -> bool:
    return outcome.decision == "in" and not outcome.waiting


def exported(key: str, out: dict[str, m.Outcome]) -> bool:
    """`core._in_set`: an example that is in, or a kept claim on at least one such example."""
    item = ITEMS[key]
    if not ships(out[key]):
        return False
    if item.kind == "claim":
        return any(ships(out[holder]) for holder in item.holders)
    return item.kind == "case"


def in_set(out: dict[str, m.Outcome]) -> tuple[int, int]:
    cases = sum(1 for key in out if ITEMS[key].kind == "case" and exported(key, out))
    claims = sum(1 for key in out if ITEMS[key].kind == "claim" and exported(key, out))
    return cases, claims


def flips_between(before: dict[str, m.Outcome], after: dict[str, m.Outcome]) -> tuple[m.Flip, ...]:
    """`core.compare_pools`: every item whose outcome or place in the exported set differs."""
    return tuple(
        m.Flip(key=key, heading=ITEMS[key].view.heading, before=before[key], after=after[key], ships=(exported(key, before), exported(key, after)))
        for key in ITEMS if (before[key], exported(key, before)) != (after[key], exported(key, after))
    )  # fmt: skip


def row(key: str, out: dict[str, m.Outcome]) -> m.Row:
    item = ITEMS[key]
    return m.Row(key=key, kind=item.kind, heading=item.view.heading, outcome=out[key], facets=item.facets, card=item.card, ships=exported(key, out))


def rule_of(terms: tuple[m.Term, ...], because: str, edits: dict[str, str] | None = None) -> m.Rule:
    terms = tuple(sorted(terms, key=lambda term: term.facet))
    effect = "edit" if edits else "out"
    digest = hashlib.sha256(json.dumps(["claim", [[term.facet, list(term.values)] for term in terms], effect, edits or {}], sort_keys=True).encode())
    return m.Rule(id=f"r-{digest.hexdigest()[:10]}", kind="claim", when=terms, effect=effect, edits=edits or {}, because=because)


def make_rule(when: dict[str, str], because: str, edits: dict[str, str] | None = None) -> m.Rule:
    return rule_of(tuple(m.Term(facet=facet, values=(value,)) for facet, value in when.items()), because, edits)


def phrase(term: m.Term) -> str:
    every = next(facet.values for facets in FACETS.values() for facet in facets if facet.name == term.facet)
    missing = [value for value in every if value not in term.values]
    if len(term.values) > 1 and len(missing) == 1:
        return f"{LABEL[term.facet]} is not {missing[0]}"
    return f"{LABEL[term.facet]} is {' or '.join(term.values)}"


def rule_say(rule: m.Rule) -> str:
    where = " and ".join(phrase(term) for term in rule.when)
    if rule.effect == "out":
        return f"Leave out every finding where {where}"
    return f"Set {' and '.join(f'{LABEL[name]} to {value}' for name, value in rule.edits.items())} on every finding where {where}"


def narrowed(rule: m.Rule, spare: list[m.Item]) -> m.Rule | None:
    """The same rule with one more term, chosen so that it no longer covers any item in `spare`."""
    used = {term.facet for term in rule.when}
    if len(used) >= m.MAX_TERMS:
        return None
    for facet in FACETS[rule.kind]:
        if facet.name not in NARROW_BY or facet.name in used:
            continue
        blocked = {item.facets[facet.name] for item in spare}
        allowed = tuple(value for value in facet.values if value not in blocked)
        if allowed:
            return rule_of((*rule.when, m.Term(facet=facet.name, values=allowed)), rule.because, dict(rule.edits) or None)
    return None


def disagreeing(rule: m.Rule, judged: dict[str, m.Judged], out: dict[str, m.Outcome]) -> tuple[m.RuleException, ...]:
    def emptied(key: str) -> bool:
        """`core._support`: a kept example that ends with no claim, where the rule leaves out a claim it still had."""
        return rule.kind == "claim" and ITEMS[key].kind == "case" and out[key].by == "empty" and any(
            claim not in judged and ITEMS[claim].mined == "in" and matches(rule.when, ITEMS[claim]) for claim in members(key, "claim")
        )  # fmt: skip

    return tuple(
        m.RuleException(row=row(key, out), rule=rule.id, stands=not emptied(key), judged=held.judgement, seq=held.seq, on_version=held.on_version, at=held.at, reviewer=held.reviewer)
        for key, held in judged.items()
        if rule.effect == "out" and held.judgement.decision == "in" and (ITEMS[key].kind == rule.kind and matches(rule.when, ITEMS[key]) or emptied(key))
    )  # fmt: skip


def subjects(rule: m.Rule, key: str) -> list[str]:
    """`core._subjects`: the items the rule covers that the judgement on `key` speaks for. A kept example speaks for its claims."""
    return [k for k in ([key] if ITEMS[key].kind == rule.kind else members(key, "claim")) if matches(rule.when, ITEMS[k])]


def agreeing(rule: m.Rule, judged: dict[str, m.Judged]) -> int:
    return sum(
        1 for key, held in judged.items()
        if rule.effect == "out" and ITEMS[key].kind == rule.kind and matches(rule.when, ITEMS[key]) and held.judgement.decision == "out"
    )  # fmt: skip


def over_budget(exceptions: int, confirms: int) -> bool:
    return exceptions > confirms // m.EXCEPTION_RATIO


def now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def new_change(base: int, **parts) -> m.Change:
    return m.Change(id=uuid.uuid4().hex, base=base, **parts)


@dataclass
class World:
    seq: int = 0
    version: int = 0
    judged: dict[str, m.Judged] = field(default_factory=dict)
    rules: dict[str, tuple[m.Rule, int]] = field(default_factory=dict)
    requests: list[m.Request] = field(default_factory=list)
    versions: list[m.VersionInfo] = field(default_factory=list)
    snapshots: dict[int, dict[str, m.Outcome]] = field(default_factory=dict)
    changes: dict[str, tuple[m.Change, m.Receipt]] = field(default_factory=dict)
    reviews: int = 0
    exported: int = 0
    rebase: bool = False

    def active(self) -> list[m.Rule]:
        return [rule for rule, _ in self.rules.values()]

    def out(self) -> dict[str, m.Outcome]:
        return outcomes(self.judged, self.active())

    def after(self, change: m.Change, at: datetime) -> tuple[dict[str, m.Judged], dict[str, tuple[m.Rule, int]]]:
        judged = dict(self.judged)
        rules = {rule_id: held for rule_id, held in self.rules.items() if rule_id not in change.retire_rules}
        for call in change.judgements:
            judged[call.item] = m.Judged(judgement=call, seq=self.seq + 1, on_version=self.version, reviewer=REVIEWER, at=at)
        for rule in change.add_rules:
            rules[rule.id] = (rule, self.seq + 1)
        return judged, rules

    def diff(self, change: m.Change, at: datetime) -> m.Diff:
        """The flips, and each disagreement that this change brings, as `core.compare` lists them."""
        before = self.out()
        judged, rules = self.after(change, at)
        active = [rule for rule, _ in rules.values()]
        after = outcomes(judged, active)
        known = {(rule.id, e.row.key) for rule in self.active() for e in disagreeing(rule, self.judged, before)}
        exceptions = tuple(
            e for rule in active for e in disagreeing(rule, judged, after)
            if (rule.id, e.row.key) not in known or self.judged.get(e.row.key) != judged[e.row.key]
        )  # fmt: skip
        return m.Diff(base=self.seq, flips=flips_between(before, after), cases_in=(in_set(before)[0], in_set(after)[0]), claims_in=(in_set(before)[1], in_set(after)[1]), exceptions=exceptions)

    def preview(self, change: m.Change) -> m.Diff:
        """`commit` without the write. A refusal is in `Diff.refused`, with its ways out."""
        diff = self.rebase_diff() if change.rebase and self.rebase else self.diff(change, now())
        return diff.model_copy(update={"refused": self.refusal(change)})

    def disputed(self) -> list[tuple[m.Rule, tuple[m.RuleException, ...], int]]:
        current = self.out()
        found = []
        for rule in self.active():
            exceptions, confirms = disagreeing(rule, self.judged, current), agreeing(rule, self.judged)
            if over_budget(len(exceptions), confirms):
                found.append((rule, exceptions, confirms))
        return found

    def verdict(self, change: m.Change) -> m.Refusal | None:
        """Why a commit of this change is refused, without the ways out."""
        if change.base != self.seq:
            return m.Refusal(reason="stale", say=STALE)
        if change.rebase and not (self.rebase and change.rebase == FINGERPRINT):
            return m.Refusal(reason="invalid", say="That is not the run the workbench found on disk.")
        for call in change.judgements:
            if call.item not in ITEMS:
                return m.Refusal(reason="unknown_item", say="That item is not in this run.", items=(call.item,))
            held = self.judged.get(call.item)
            if held and call.revises != held.seq:
                return m.Refusal(reason="revision", say="This item already has a judgement. Confirm that you want to replace it.", items=(call.item,))
        if self.disputed() and (change.export or (change.add_rules and not change.retire_rules)):
            return m.Refusal(reason="contested", say="A rule is contested. Settle it before you add a rule or export.")
        judged, rules = self.after(change, now())
        after = outcomes(judged, [rule for rule, _ in rules.values()])
        for rule in change.add_rules:
            exceptions, confirms = disagreeing(rule, judged, after), agreeing(rule, judged)
            if over_budget(len(exceptions), confirms):
                return m.Refusal(
                    reason="born_contested", items=tuple(e.row.key for e in exceptions),
                    say=f"This rule disagrees with {len(exceptions)} of {confirms + len(exceptions)} judgements. Narrow it or revise those judgements.",
                )  # fmt: skip
        return None

    def refusal(self, change: m.Change) -> m.Refusal | None:
        found = self.verdict(change)
        if found and found.reason == "born_contested":
            rule = next(rule for rule in change.add_rules if any(subjects(rule, key) for key in found.items))
            return found.model_copy(update={"ways_out": self.fixes(rule)})
        if found and found.reason == "contested":
            return found.model_copy(update={"ways_out": tuple(way for rule, *_ in self.disputed() for way in self.fixes(rule))})
        return found

    def propose(self, say: str, **parts) -> m.Proposal | None:
        """A suggestion measured the way `core._proposal` measures it. None when a commit of it is refused.

        The change id is a hash of the change, so the same suggestion on the same dataset is the same change.
        `flips` and `sample` count the unjudged items whose decision, edits or waiting change, or that leave
        or return with their example. An example that becomes empty is one of them.
        """
        change = m.Change(id="", base=self.seq, **parts)
        name = hashlib.sha256(json.dumps(change.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()[:20]
        change = change.model_copy(update={"id": f"change-{name}"})
        if self.verdict(change):
            return None
        diff = self.diff(change, now())
        keys = [flip.key for flip in diff.flips if flip.key not in self.judged and (content(flip.before), flip.ships[0]) != (content(flip.after), flip.ships[1])]
        current = self.out()
        kept = [flip.key in self.judged for flip in diff.flips if flip.after.by == "empty" and flip.before.decision == "in"]
        return m.Proposal(
            id=f"p-{name}", say=say, change=change, flips=len(keys),
            cases_emptied=kept.count(False), kept_emptied=kept.count(True),
            cases_returned=sum(1 for flip in diff.flips if flip.key in keys and flip.before.by == "empty" and flip.after.decision == "in"),
            confirms=sum(agreeing(rule, self.judged) for rule in change.add_rules),
            exceptions=diff.exceptions, sample=tuple(row(key, current) for key in keys[:5]),
        )  # fmt: skip

    def fixes(self, rule: m.Rule) -> tuple[m.Proposal, ...]:
        """The ways out `core._fixes` offers: narrow the rule, revise the judgements that disagree, or retire it."""
        active = rule.id in self.rules
        retire = (rule.id,) if active else ()
        add = () if active else (rule,)
        conflicts = disagreeing(rule, self.judged, outcomes(self.judged, [*self.active(), *add]))
        ways: list[m.Proposal | None] = []
        if conflicts:
            narrower = narrowed(rule, [ITEMS[key] for e in conflicts for key in subjects(rule, e.row.key)])
            if narrower:
                ways.append(self.propose(f"Narrow it. {rule_say(narrower)}", add_rules=(narrower,), retire_rules=retire))
            revised = tuple(
                m.Judgement(
                    item=e.row.key, decision="in" if rule.edits else "out", revises=e.seq,
                    edits={**e.judged.edits, **rule.edits} if rule.edits else {},
                    text="Revised to agree with the rule." + (f" Earlier note: {e.judged.text}" if e.judged.text else ""),
                )
                for e in conflicts
            )  # fmt: skip
            noun = "judgement" if len(revised) == 1 else "judgements"
            option = self.propose(f"Revise {len(revised)} earlier {noun} to agree with this rule", add_rules=add, judgements=revised)
            if not option and not active:
                option = self.propose("Revise the earlier judgements only", judgements=revised)
            if option:
                ways.append(option.model_copy(update={"revises": conflicts}))
        if active:
            ways.append(self.propose("Retire this rule", retire_rules=retire))
        return tuple(way for way in ways if way)

    def ladder(self, call: m.Judgement) -> tuple[m.Proposal, ...]:
        item = ITEMS[call.item]
        if item.kind != "claim" or (call.decision == "in" and not call.edits):
            return ()
        rungs: list[m.Proposal] = []
        for facets in (("raised_by", "person_replied", "top_dir"), ("raised_by", "person_replied"), ("raised_by",)):
            rule = make_rule({name: item.facets[name] for name in facets}, call.text, dict(call.edits) or None)
            rung = self.propose(rule_say(rule), add_rules=(rule,))
            if rung and rung.flips and not (rungs and rungs[-1].flips == rung.flips):
                rungs.append(rung)
        return tuple(rungs)

    def contests(self) -> tuple[m.Contest, ...]:
        return tuple(
            m.Contest(rule=rule, say=rule_say(rule), confirms=confirms, exceptions=exceptions, ways_out=self.fixes(rule))
            for rule, exceptions, confirms in self.disputed()
        )

    def health(self) -> m.Health:
        out = self.out()
        cases, claims = in_set(out)
        whole = sum(
            1 for key, o in out.items()
            if ITEMS[key].kind == "case" and o.decision == "in" and all(k in self.judged for k in [key, *members(key, "claim")])
        )  # fmt: skip
        contested = len(self.disputed())
        trust = round(min(1.0, 0.75 + 0.02 * self.reviews), 2)
        return m.Health(
            trust=trust, ready=trust >= m.TRUST_TARGET and not contested, cases_in=cases, claims_in=claims, judged=whole,
            spot=m.Sample(n=3 + self.reviews, yes=2 + self.reviews), missed=m.Sample(n=6, yes=1),
            rules=len(self.rules), special_cases=sum(len(group.rows) for group in self.one_offs()), contested=contested,
            waiting=sum(1 for o in out.values() if o.waiting), requests=len(self.requests),
        )  # fmt: skip

    def one_offs(self) -> tuple[m.OneOffs, ...]:
        out = self.out()
        unjudged_out = outcomes({}, self.active())
        groups: dict[str, list[m.Row]] = {}
        for key, held in self.judged.items():
            if out[key].decision != unjudged_out[key].decision or out[key].edits != unjudged_out[key].edits:
                groups.setdefault(held.judgement.text, []).append(row(key, out))
        return tuple(m.OneOffs(reason=reason, rows=tuple(rows)) for reason, rows in groups.items())

    def commit(self, change: m.Change, at: datetime | None = None) -> m.Receipt:
        """The change id is an idempotency key. The same change again gets the first receipt. The same id
        on a different change is refused as stale."""
        if change.id in self.changes:
            first, receipt = self.changes[change.id]
            if first != change:
                raise m.Refused(m.Refusal(reason="stale", say=STALE))
            return receipt
        at = at or now()
        refusal = self.refusal(change)
        if refusal:
            raise m.Refused(refusal)
        was = {rule.id for rule, *_ in self.disputed()}
        diff = self.rebase_diff() if change.rebase else self.diff(change, at)
        self.judged, self.rules = self.after(change, at)
        self.requests += change.requests
        self.seq += 1
        self.reviews += bool(change.judgements)
        self.rebase = self.rebase and not change.rebase
        if any(ships(flip.before) != ships(flip.after) or flip.before.edits != flip.after.edits for flip in diff.flips):
            self.version += 1
            self.snapshots[self.version] = self.out()
            health = self.health()
            self.versions.append(m.VersionInfo(
                version=self.version, seq=self.seq, at=at, reviewer=REVIEWER, summary=summary(change),
                cases_in=health.cases_in, claims_in=health.claims_in, trust=health.trust,
            ))  # fmt: skip
        receipt = m.Receipt(
            seq=self.seq, version=self.version, diff=diff, health=self.health(),
            suggestions=self.ladder(change.judgements[0]) if len(change.judgements) == 1 else (),
            contests=tuple(contest for contest in self.contests() if contest.rule.id not in was),
            export=self.export() if change.export else None,
        )  # fmt: skip
        self.changes[change.id] = (change, receipt)
        return receipt

    def export(self) -> m.ExportInfo:
        cases, claims = in_set(self.out())
        out_dir = f"{RUN}/workbench/exports/v{self.version}"
        return m.ExportInfo(dir=out_dir, files={name: f"{out_dir}/{name}" for name in ("cases.jsonl", "answers.jsonl", "run_info.json")}, cases=cases, claims=claims, listed=claims)

    # ------------------------------------------------------------ read models

    def state(self) -> m.StateView:
        return m.StateView(
            run="findings-demo", spec_name="infra-review", reviewer=REVIEWER, seq=self.seq, version=self.version, health=self.health(),
            facets=FACETS,
            funnel={"episodes": 46, "admitted": 16, "control": 3, "rejected: verify: no claim supported": 1, "skipped: all drafts dropped": 9, "skipped: control candidate not selected": 17},
            problems=("2 episodes could not be rebuilt offline. Their thread text is missing from the cache.",),
            rebase=self.rebase_diff() if self.rebase else None,
        )  # fmt: skip

    def rebase_diff(self) -> m.Diff:
        """As if the run was mined again. A judged claim is gone from the run, a candidate the expert asked
        for is now labelled, a rejected example is admitted, and a kept claim reads differently. `rebase`
        holds the fingerprint that a rebase change has to send back. The world itself does not move: only
        the banner goes away."""
        out = self.out()
        cases, claims = in_set(out)
        came, gone, back, reworded = draft_key(4, 6), claim_key(19, 2), case_key(14), claim_key(10, 8)
        absent = m.Outcome(decision="out", by="mined")
        after = {**out, came: absent, gone: absent, back: m.Outcome(decision="in", by="mined")}
        return m.Diff(
            base=self.seq, cases_in=(cases, cases + 1), claims_in=(claims, claims + 1), rebase=FINGERPRINT,
            flips=flips_between(out, after),
            orphans=tuple(row(key, out) for key in (gone, came) if key in self.judged),
            rulings_met=(row(came, out),) if out[came].waiting else (),
            rewritten=(row(reworded, after),) if exported(reworded, after) else (),
        )  # fmt: skip

    def part(self, key: str, out: dict[str, m.Outcome]) -> m.Part:
        item = ITEMS[key]
        editable = {facet.name: facet.values for facet in FACETS[item.kind] if facet.editable}
        return m.Part(
            key=key, kind=item.kind, outcome=out[key], mined=m.Mined(decision=item.mined, why=item.mined_why), judged=self.judged.get(key),
            view=item.view, fields={name: out[key].edits.get(name, item.facets[name]) for name in editable}, editable=editable,
            chips=tuple(m.Chip(term=m.Term(facet=name, values=(value,)), say=f"{LABEL[name]} is {value}") for name, value in item.facets.items()),
            can_include=item.can_include, ships=exported(key, out),
        )  # fmt: skip

    def card(self, key: str, lane: m.Lane = "direct", why: str = "You opened this item.") -> m.Card:
        home = ITEMS[ITEMS[key].card]
        out = self.out()
        keys = [home.key, *members(home.key, "claim"), *members(home.key, "draft")]
        return m.Card(
            key=home.key, lane=lane, why=why, title=home.view.heading, url=home.view.links[0], input=home.view.input,
            parts=tuple(self.part(k, out) for k in keys),
        )  # fmt: skip

    def batch(self, k: int) -> m.Batch:
        def done(n: int, lane: str) -> bool:
            keys = [case_key(n), *members(case_key(n), "claim"), *(members(case_key(n), "draft") if lane == "leftout" else [])]
            return all(key in self.judged for key in keys)

        todo = [(n, lane, why) for n, lane, why in BATCH if not done(n, lane)][:k]
        return m.Batch(seq=self.seq, version=self.version, health=self.health(), cards=tuple(self.card(case_key(n), lane, why) for n, lane, why in todo))

    def page(self, query: dict[str, list[str]]) -> m.Page:
        def one(name: str) -> str:
            return query.get(name, [""])[0]

        out = self.out()
        rows = [row(key, out) for key in ITEMS]
        needle = one("q").lower()
        wanted = [(name.removeprefix("f."), values) for name, values in query.items() if name.startswith("f.")]
        keep = [
            r for r in rows
            if (not one("kind") or r.kind == one("kind"))
            and (not one("decision") or r.outcome.decision == one("decision"))
            and (not one("by") or r.outcome.by.split(":")[0] == one("by"))
            and (one("waiting") not in ("true", "1") or r.outcome.waiting)
            and (not needle or needle in r.heading.lower() or any(needle in text.lower() for text in ITEMS[r.key].view.texts.values()))
            and all(r.facets.get(name) in values for name, values in wanted)
        ]  # fmt: skip
        offset, limit = int(one("offset") or 0), int(one("limit") or 50)
        return m.Page(total=len(keep), rows=tuple(keep[offset : offset + limit]))

    def policy(self) -> m.Policy:
        out = self.out()
        contests = self.contests()
        contested = {contest.rule.id for contest in contests}
        duplicates = make_rule({"top_dir": "monitor"}, "duplicate of a finding on another change")
        tidy = None if duplicates.id in self.rules else self.propose(rule_say(duplicates), add_rules=(duplicates,))
        return m.Policy(
            rules=tuple(
                m.RuleView(
                    rule=rule, say=rule_say(rule), decides=sum(1 for o in out.values() if o.by == f"rule:{rule.id}"),
                    confirms=agreeing(rule, self.judged), exceptions=disagreeing(rule, self.judged, out), contested=rule.id in contested,
                    added_seq=seq, added_by=REVIEWER,
                )
                for rule, seq in self.rules.values()
            ),
            one_offs=self.one_offs(),
            tidy=(tidy,) if tidy and tidy.flips else (),
            contests=contests,
            waiting=tuple(row(key, out) for key, o in out.items() if o.waiting),
            requests=tuple(self.requests),
        )  # fmt: skip

    def version_diff(self, old: int, new: int) -> m.Diff:
        before, after = self.snapshots[old], self.snapshots[new]
        return m.Diff(base=self.seq, flips=flips_between(before, after), cases_in=(in_set(before)[0], in_set(after)[0]), claims_in=(in_set(before)[1], in_set(after)[1]))

    def handoff(self) -> m.Handoff:
        out = self.out()
        actors = {r.actor: r.actor_kind for r in self.requests if r.kind == "actor" and r.actor and r.actor_kind}
        spec_next = f"{RUN}/workbench/handoff/spec.next.yaml"
        return m.Handoff(
            spec_next=spec_next if actors else None,
            rulings=tuple(
                m.Ruling(item=key, heading=ITEMS[key].view.heading, mined_why=ITEMS[key].mined_why, text=self.judged[key].judgement.text)
                for key, o in out.items() if o.waiting
            ),
            actors=actors, notes=tuple(r.text for r in self.requests if r.kind == "note"),
            command=f"evalminer run --spec {spec_next if actors else RUN + '/spec.lock.yaml'} --out runs/demo-2",
        )  # fmt: skip


def summary(change: m.Change) -> str:
    said = []
    if change.judgements:
        said.append(f"{len(change.judgements)} judgement{'s' if len(change.judgements) > 1 else ''}")
    said += [f"Rule added: {rule_say(rule)}" for rule in change.add_rules]
    if change.retire_rules:
        said.append(f"{len(change.retire_rules)} rule{'s' if len(change.retire_rules) > 1 else ''} retired")
    if change.rebase:
        said.append("Rebased on the new run")
    return ". ".join(said) or "No change to the set"


def seeded(rebase: bool) -> World:
    """The world the page opens on, made by committing a short script through the same `commit`."""
    world = World()
    world.snapshots[0] = world.out()
    cases, claims = in_set(world.snapshots[0])
    world.versions.append(m.VersionInfo(version=0, seq=0, at=None, reviewer="", summary="The mined set", cases_in=cases, claims_in=claims, trust=0.0))
    low = m.Term(facet="severity", values=("low",))
    script: list[dict] = [
        {"add_rules": (make_rule({"severity": "low"}, "too minor to test a reviewer on"),)},
        {"judgements": (m.Judgement(item=claim_key(5, 16), decision="out", reasons=(low,), text="a product choice, not a defect"),)},
        {"judgements": tuple(m.Judgement(item=claim_key(n, e), decision="in", text="a real defect, even though a bot raised it") for n, e in ((10, 8), (12, 10)))},
        {"add_rules": (make_rule({"top_dir": "k8s"}, "cluster problems page the on-call", {"severity": "high"}),)},
        {"judgements": tuple(m.Judgement(item=claim_key(n, e), decision="out", text="duplicate of a finding on another change") for n, e in ((19, 2), (15, 13)))},
        {"judgements": (m.Judgement(item=claim_key(12, 11), decision="out", text="cannot be reproduced from the diff alone"),)},
        {"add_rules": (make_rule({"file_type": "py", "person_replied": "no"}, "settings remarks nobody acted on"),)},
        {"judgements": (m.Judgement(item=draft_key(4, 6), decision="in", text="a real outage risk, and the probe was never fixed"),)},
        {"judgements": tuple(m.Judgement(item=key, decision="in") for key in (case_key(20), claim_key(20, 9)))},
        {"requests": (m.Request(id="q-1", kind="note", text="Please also mine the review comments on the pipeline repository."),
                      m.Request(id="q-2", kind="actor", actor="lintbot", actor_kind="system"))},
    ]  # fmt: skip
    for step, parts in enumerate(script):
        world.commit(new_change(world.seq, **parts), START + timedelta(hours=7 * step))
    world.rebase = rebase
    return world


# ---------------------------------------------------------------- http


def dump(value: object) -> bytes:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    elif isinstance(value, list):
        value = [entry.model_dump(mode="json") for entry in value]
    return json.dumps(value).encode()


def say(status: int, text: str) -> tuple[int, str, bytes]:
    return status, JSON, dump({"say": text})


def static(name: str) -> tuple[int, str, bytes]:
    path = STATIC / name
    if "/" in name or name.startswith(".") or path.suffix not in CONTENT_TYPES or not path.is_file():
        return say(404, "No such file.")
    return 200, CONTENT_TYPES[path.suffix], path.read_bytes()


def route(world: World, method: str, path: str, query: dict[str, list[str]], body: bytes, content_type: str) -> tuple[int, str, bytes]:
    def number(name: str, default: int) -> int:
        return int(query.get(name, [default])[0])

    if method == "GET":
        if path == "/":
            return static("index.html")
        if path.startswith("/static/"):
            return static(path.removeprefix("/static/"))
        if path.startswith("/api/card/"):
            key = unquote(path.removeprefix("/api/card/"))
            return (200, JSON, dump(world.card(key))) if key in ITEMS else say(404, "That item is not in this run.")
        if path == "/api/diff":
            old, new = number("from", 0), number("to", world.version)
            if old not in world.snapshots or new not in world.snapshots:
                return say(404, "No such version.")
            return 200, JSON, dump(world.version_diff(old, new))
        reads = {
            "/api/state": world.state, "/api/batch": lambda: world.batch(number("k", 5)), "/api/items": lambda: world.page(query),
            "/api/policy": world.policy, "/api/versions": lambda: list(world.versions), "/api/handoff": world.handoff,
        }  # fmt: skip
        return (200, JSON, dump(reads[path]())) if path in reads else say(404, "No such route.")

    if method == "POST" and path in ("/api/preview", "/api/commit"):
        if not content_type.startswith(JSON):
            return say(415, "Send the change as JSON.")
        try:
            change = m.Change.model_validate_json(body)
        except ValidationError as error:
            return say(422, f"That is not a valid change: {error.errors()[0]['msg']} at {'.'.join(map(str, error.errors()[0]['loc']))}.")
        if path == "/api/preview":
            return 200, JSON, dump(world.preview(change))
        try:
            return 200, JSON, dump(world.commit(change))
        except m.Refused as refused:
            return 409, JSON, dump(refused.refusal)
    return say(404, "No such route.")


def serve(port: int, rebase: bool, delay: float) -> None:
    world = seeded(rebase)
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def answer(self) -> None:
            url = urlsplit(self.path)
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            time.sleep(delay)
            with lock:
                status, content_type, payload = route(world, self.command, url.path, parse_qs(url.query), body, self.headers.get("Content-Type", ""))
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = answer

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"mock workbench on http://127.0.0.1:{port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


build_items()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8771)
    parser.add_argument("--rebase", action="store_true", help="open on the rebase banner, as if the run was mined again")
    parser.add_argument("--delay", type=float, default=0.0, help="seconds to wait before each answer, to see loading states")
    args = parser.parse_args()
    serve(args.port, args.rebase, args.delay)
