"""The pure half of the studio: examples, their ids, the next revision, the pool the engine loads, the brief.

No I/O, no clock, no model. An example's id is the hash of its text, so a judgement can only apply to text the
expert saw. A revision is a list of examples. `to_pool` turns it into the pool that `open_workbench` loads, so the
engine cannot tell a studio project from a mined run.

The stream (STREAM.md) changes a revision in place. A family is an example and every text it had. One row of a
family is live, and the stream shows that one. A row the expert judged never leaves the ledger: it is hidden, so
its judgement keeps the text it was made on. `land` puts an edit or a model's result into the rows, `take_back`
undoes one landing, and `landing_change` writes the one engine change of either.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import datetime
from typing import Literal

from evalminer.cases import Case, Written
from evalminer.spec import Cut, EventSelector, PluginRef, WorkflowSpec, WrittenLabel
from evalminer.studio.model import (
    BRIEF_CHARS,
    MAX_AXES,
    MAX_CHECKS,
    MAX_PREFS,
    MAX_VALUES,
    NEAR,
    Axis,
    BriefLine,
    Changed,
    Check,
    ExampleView,
    JobKind,
    NoteRef,
    Plan,
    Pref,
    Proposed,
    StreamRow,
    Unread,
)
from evalminer.timeline import Frozen
from evalminer.workbench.model import (
    MAX_RULES,
    Change,
    Decision,
    Entry,
    Facet,
    Item,
    ItemKey,
    ItemView,
    Judgement,
    Outcome,
    Pool,
    Remark,
    Rule,
    RuleView,
    Term,
)

DERIVED = ("origin", "born", "answer check", "points")
"""Facets that code derives for every answer."""
LABELS = {"origin": "source", "born": "added in version", "points": "grading points"}
"""What a card and a lesson sentence call a derived facet. Rules and logs keep the name."""
RESERVED = frozenset({*DERIVED, "mentions", *Written.model_fields})
"""Names a tag or a check cannot take: the workbench's facets, and the fields of the answer that a tag is stored beside."""
UNSET = "unset"
"""The value of a tag on an example that has none, such as a row imported before the tag existed."""
FIELD_CHARS = 600
NAME_CHARS = 40
LINE = 108
"""The most one lesson or check line of the brief holds. A longer sentence is cut, so the brief has a fixed bound."""
PLAN_CHARS = BRIEF_CHARS - (MAX_RULES + MAX_CHECKS) * (LINE + 1)
"""What is left of the brief for the plan's own lines."""
PASSAGE_CHARS = 1200
MATERIAL_CHARS = 12_000
"""The most material one ask carries."""
IMPORT = "import"
"""The id of the part that holds the rows of the set files."""
HELD = "This example matches a lesson that waits for a second match. Keep it if it belongs in the set."
MISFIT = "tag does not fit"
RETAGGED = "tag changed by the answer check"
"""The label of the card text that says which tag the answer check changed, and why."""
SAME = "Tests the same fact as"
"""How the reason of a repeated example starts. The title of the example that stays follows it."""
SAME_FACT = "same fact"
"""The one funnel count of every example that repeats another. Each has its own reason, since the reason names a title."""
REPLACED = "You judged this example again after this note, so the note was set aside."
DROPPED = "left out by an instruction"
"""The reason of an example that an instruction for the whole set took out. Its detail holds the instruction."""
SUPERSEDED = "replaced"
"""The reason of a row that is not the live row of its family: a later text took its place. The engine counts a
judgement as the expert's own exception only when it differs from the default, so the default of such a row is out."""
LANDING = "land-"
"""How the id of a landing's own change starts. Its judgements are bookkeeping, not the expert's words."""
INSTRUCT = "instruct"
"""The kind of the job that carries out an instruction. The page cannot start it with POST /api/studio/jobs."""

Verified = Literal["agreed", "disagreed", "not checked"]


class Example(Frozen):
    """One line of a revision's ledger.jsonl."""

    id: str
    title: str
    input: str
    answer: str
    points: tuple[str, ...] = ()
    tags: dict[str, str] = {}
    checks: dict[str, str] = {}
    """check name -> yes | no."""
    unanswered: dict[str, str] = {}
    """check name -> why the model gave no answer, as a sentence. `settle` leaves the example out for a check in use."""
    status: Literal["in", "out"] = "in"
    why: str = ""
    """near-duplicate | answer check disagreed | not checked | tag does not fit | Tests the same fact as “<title>”"""
    detail: str = ""
    verified: Verified = "not checked"
    origin: Literal["imported", "generated", "rewritten", "edited"]
    """edited: the expert typed it in place."""
    born: int
    """The revision that first carried it."""
    family: str
    """The id of the example a chain of rewrites started from."""
    at: datetime
    replaces: str | None = None
    note: int | None = None
    """On a rewrite: the seq of the note that asked for it."""
    ask: str | None = None
    """The key of the model ask that wrote it. The request and the reply are in the cache."""
    sources: tuple[str, ...] = ()
    """Ids of the material passages the model said it used."""
    kept: bool = False
    """An expert kept it in the set it was exported from. Two such rows are never each other's near-duplicate."""
    retagged: dict[str, str] = {}
    """tag -> the sentence that says which value the answer check replaced, and why."""
    same: str | None = None
    """The example that tests the same fact and stays in its place. Set only on a row that is left out for it."""


class Slot(Frozen):
    n: int
    tags: dict[str, str]


class Draft(Frozen):
    """What one job made: jobs/<id>/draft.json. It is not a pool and not a change.

    A row's status here says nothing about checks. Which checks are in use is known only when the expert chose the
    parts, so `settle` decides that at the offer.
    """

    job: str
    kind: JobKind | Literal["instruct"]
    read_through: int
    read_within: int | None = None
    """With `read_through`, how far the job read the notes: see `read_to`."""
    plan: Plan
    name: str = ""
    """From a plan job: what the model calls the eval set. Used when the person gave no name."""
    rows: tuple[Example, ...] = ()
    parts: tuple[Proposed, ...] = ()
    unread: tuple[Unread, ...] = ()
    checks: dict[str, dict[str, str]] = {}
    """check name -> example id -> yes | no, for the examples the set already had."""
    files: tuple[str, ...] = ()
    """Digests of the set files whose rows this draft holds."""
    summary: str = ""
    """One sentence for the job chip. From an instruction: the model's one line for the expert."""
    failed_asks: int = 0
    remember: str = ""
    """From an instruction: the preference the model took from it, or empty."""
    dropped: tuple[str, ...] = ()
    """From an instruction for the whole set: the examples the model would take out."""
    every: bool = False
    """From an instruction for the whole set: the model was told to work through every example."""
    saw: tuple[int, int] | None = None
    """From an instruction: the log seq and the revision its input was frozen at. A landing leaves what moved since."""


class Incomplete(Exception):
    """A row has no answer to a check that a lesson names."""


class Unfit(Exception):
    """Rows carry tag values that the plan cannot take. The message is one sentence for the person."""


def example_id(input: str, answer: str, points: Sequence[str]) -> str:
    body = json.dumps([input, answer, list(points)], ensure_ascii=False, separators=(",", ":"))
    return "x-" + hashlib.sha256(body.encode()).hexdigest()[:12]


def case_key(id: str) -> ItemKey:
    return f"case:{id}"


def answer_key(id: str) -> ItemKey:
    return f"claim:{id}/a"


def example_of(key: ItemKey) -> str:
    """The example an item belongs to. Both items of an example name it."""
    return key.split(":", 1)[-1].split("/", 1)[0]


def label(facet: str) -> str:
    return LABELS.get(facet, facet)


def view(row: Example) -> ExampleView:
    return ExampleView(key=case_key(row.id), title=row.title, input=row.input, answer=row.answer, points=row.points,
                       tags=row.tags)


def _words(text: str) -> frozenset[str]:
    return frozenset(re.findall(r"\w+", text.lower()))


def near(a: str, b: str) -> bool:
    """The word sets of two inputs overlap by NEAR or more."""
    left, right = _words(a), _words(b)
    union = left | right
    return bool(union) and len(left & right) / len(union) >= NEAR


def allocate(
    plan: Plan, have: Mapping[tuple[str, str], int], n: int, *, start: int = 1, fixed: Mapping[str, str] | None = None,
) -> list[Slot]:
    """`n` slots that level every tag value. Among values with the same count, the least used combination comes first."""
    counts = Counter({(axis.name, value): have.get((axis.name, value), 0) for axis in plan.axes for value in axis.values})
    combos: Counter[tuple[str, ...]] = Counter()
    slots = []
    for index in range(n):
        tags: dict[str, str] = {}
        prefix: tuple[str, ...] = ()
        for axis in plan.axes:
            if fixed and axis.name in fixed:
                value = fixed[axis.name]
            else:
                low = min(counts[axis.name, v] for v in axis.values)
                value = min((v for v in axis.values if counts[axis.name, v] == low), key=lambda v: combos[*prefix, v])
            counts[axis.name, value] += 1
            prefix = (*prefix, value)
            combos[prefix] += 1
            tags[axis.name] = value
        slots.append(Slot(n=start + index, tags=tags))
    return slots


def tally(rows: Iterable[Example]) -> dict[tuple[str, str], int]:
    """Examples in the set per tag value."""
    return dict(Counter((name, value) for row in rows if row.status == "in" for name, value in row.tags.items()))


def revise(
    prev: Sequence[Example], judged: Mapping[str, Decision], draft: Draft, accept: Collection[str],
) -> tuple[Example, ...]:
    """The rows of the next revision. Enforces invariant C: a judged row is copied as it is, with new check answers.

    `judged` maps each example that has a judgement to "out" when the expert left out any part of it, else "in".
    A check answer the set has recorded is never replaced. `redefined` says when the draft's answers do not fit.
    """
    accepted = [part for part in draft.parts if part.id in accept]
    wanted = {example_of(v.key) for part in accepted for v in part.after}
    fixed = {example_of(part.before.key) for part in accepted if part.kind == "fix" and part.before}

    def answered(row: Example) -> Example:
        new = {name: values[row.id] for name, values in draft.checks.items() if row.id in values and name not in row.checks}
        return row.model_copy(update={"checks": {**row.checks, **new}}) if new else row

    rows = [answered(row) for row in prev if row.id in judged or row.id not in fixed]
    have = {row.id for row in rows}
    texts = [(row.family, _words(row.input), row.kept) for row in rows if row.status == "in"]
    for row in draft.rows:
        if row.id not in wanted or row.id in have:
            continue
        if row.replaces is not None and judged.get(row.replaces) == "in":
            continue
        if row.status == "in":
            words = _words(row.input)
            twin = any(family != row.family and not (kept and row.kept) and words | other
                       and len(words & other) / len(words | other) >= NEAR for family, other, kept in texts)
            if twin:
                row = row.model_copy(update={"status": "out", "why": "near-duplicate",
                                             "detail": "Its question is nearly the same as another example's."})
            else:
                texts.append((row.family, words, row.kept))
        have.add(row.id)
        rows.append(row)
    return tuple(rows)


def refit(row: Example, misfits: Sequence[tuple[str, str, str]]) -> Example:
    """A new row under the tags the answer check says fit. `misfits` is (tag, the value that fits or "", why).

    A value replaces the one the slot gave, so the row ships under a tag its text agrees with. With no value that
    fits, the row is left out. The reply's check made sure each value is one the plan lists.
    """
    for tag, value, why in misfits:
        old = row.tags.get(tag, UNSET)
        if value == old:
            continue
        if not value:
            detail = f"The answer check found no value of {tag} that fits this example. It was written as {old}. {why}"
            return row.model_copy(update={"status": "out", "why": MISFIT, "detail": detail})
        said = f"The answer check changed {tag} from {old} to {value}. {why}"
        row = row.model_copy(update={"tags": {**row.tags, tag: value}, "retagged": {**row.retagged, tag: said}})
    return row


def repeats(
    rows: Sequence[Example], groups: Sequence[tuple[str, Sequence[str]]], held: Mapping[str, str],
) -> list[Example]:
    """The new rows, with every example that repeats a fact left out except the first one that tests it.

    `groups` is (the fact, the ids of the examples that test it). Groups that share an example are one group, so
    the replies of several asks add up. `held` maps the examples the set holds to their titles. The first of a
    group is an example the set holds, else the first new row that no other check left out. Only a new row changes.
    """
    root: dict[str, str] = {}

    def find(name: str) -> str:
        while root.setdefault(name, name) != name:
            name = root[name]
        return name

    facts: dict[str, str] = {}
    for fact, names in groups:
        for name in names:
            facts.setdefault(name, fact)
            root[find(name)] = find(names[0])
    first = {}
    for name, title in held.items():
        if name in root:
            first.setdefault(find(name), (name, title))
    result = []
    for row in rows:
        if row.id in root and row.status == "in":
            name, title = first.setdefault(find(row.id), (row.id, row.title))
            if name != row.id:
                detail = (f"{facts[row.id]} “{title}” already tests this. "
                          "Keep this example if the set should test it twice.")
                row = row.model_copy(update={"status": "out", "why": f"{SAME} “{title}”", "detail": detail,
                                             "same": name})
        result.append(row)
    return result


def settle(row: Example, used: Collection[str]) -> Example:
    """The row against the checks in use. A candidate with no answer to one of them is left out as not checked.

    Answers and failures of a check that is not in use are dropped, so they cannot outlive its question.
    """
    row = row.model_copy(update={"checks": {name: answer for name, answer in row.checks.items() if name in used},
                                 "unanswered": {name: why for name, why in row.unanswered.items() if name in used}})
    if row.status == "out" or not row.unanswered:
        return row
    return row.model_copy(update={"status": "out", "why": "not checked", "detail": next(iter(row.unanswered.values()))})


def expected(draft: Draft) -> list[Example]:
    """The draft's rows as they land when every check the job knew is in use."""
    names = {check.name for check in draft.plan.checks} | {part.check.name for part in draft.parts if part.check}
    return [settle(row, names) for row in draft.rows]


def redefined(checks: Iterable[Check], draft: Draft) -> str | None:
    """The name of a check that the draft answered under another question than the plan's, or None."""
    now = {check.name: (check.question, check.bad) for check in checks}
    known = [*draft.plan.checks, *(part.check for part in draft.parts if part.check)]
    return next((c.name for c in known if now.get(c.name, (c.question, c.bad)) != (c.question, c.bad)), None)


def files_read(draft: Draft, accept: Collection[str]) -> tuple[str, ...]:
    """The set files a revision made from these parts has read. A file whose rows were turned down stays unread."""
    offered = any(part.id == IMPORT for part in draft.parts)
    return draft.files if IMPORT in accept or not offered else ()


def _count(n: int, cap: int) -> str:
    return str(n) if n < cap else f"{cap}+"


def _item_words(heading: str, texts: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(_words(" ".join((heading, *texts)))))


def spec_for(name: str, sentence: str, plan: Plan) -> WorkflowSpec:
    """The topic as a WorkflowSpec. `evidence` and `cut` hold fixed values that nothing reads."""
    return WorkflowSpec(
        name=name, description=sentence or plan.task, source=PluginRef(kind="studio"),
        evidence=EventSelector(kinds=("written",)), cut=Cut(strategy="first_evidence"),
        label=WrittenLabel(shape="written", tags={axis.name: axis.values for axis in plan.axes}),
        export=PluginRef(kind="examples"),
    )


def to_pool(
    spec: WorkflowSpec, plan: Plan, rows: Sequence[Example], fingerprint: str, passages: Mapping[str, str] | None = None,
    history: Collection[str] = (),
) -> Pool:
    """Two items per row, and the facets. `problems` is always empty, so the session never calls the miner's importer.

    The example item is always mined in. The answer item carries the row's status, so keeping a left-out answer
    puts its example in the set at once. The answer of a row that is not live (`history` is the revision's) is
    left out as SUPERSEDED and is the same in every other field. Raises Incomplete.
    """
    passages = passages or {}
    hidden = not_live(rows, history)
    checks = [check.name for check in plan.checks]
    items: dict[ItemKey, Item] = {}
    seen: dict[str, Counter[str]] = {}
    for row in rows:
        missing = [name for name in checks if name not in row.checks]
        if missing and row.status == "in":
            raise Incomplete(f"{row.id} has no answer to the check “{missing[0]}”.")
        ckey, akey = case_key(row.id), answer_key(row.id)
        case = Case(id=row.id, episode_id=row.id, state_id="", pin={}, revision_at=row.at, family_id=row.family,
                    channel=spec.label.channel,
                    attrs={"input": row.input, "title": row.title, "origin": row.origin, "born": row.born})
        own = {axis.name: row.tags[axis.name] for axis in plan.axes if axis.name in row.tags}
        facets = {
            **{axis.name: row.tags.get(axis.name, UNSET) for axis in plan.axes},
            **{name: row.checks[name] for name in checks if name in row.checks},
            "origin": row.origin, "born": str(row.born), "answer check": row.verified,
            "points": _count(len(row.points), 5),
        }
        for name, value in facets.items():
            seen.setdefault(name, Counter())[value] += 1
        texts = {"answer": row.answer}
        if row.points:
            texts["grading points"] = "\n".join(f"- {point}" for point in row.points)
        if row.detail:
            texts["left out because"] = row.detail
        # The words of an item feed the `mentions` facet, and the sentence about a changed tag is not the example's text.
        words = _item_words(row.title, texts.values())
        if row.retagged:
            texts[RETAGGED] = "\n".join(row.retagged.values())
        thread = tuple(Remark(actor=source, actor_kind="system", at=row.at, body=passages[source])
                       for source in row.sources if source in passages)
        head = ItemView(heading=row.title, input=row.input)
        items[ckey] = Item(key=ckey, kind="case", episode_id=row.id, card=ckey, claim_keys=(akey,), mined="in",
                           mined_why="", can_include=True, facets={}, words=_item_words(row.title, (row.input,)),
                           case=case, view=head)
        items[akey] = Item(
            key=akey, kind="claim", episode_id=row.id, card=ckey, holders=(ckey,),
            mined="out" if row.id in hidden else row.status,
            mined_why=SUPERSEDED if row.id in hidden else row.why if row.status == "out" else "", can_include=True,
            claim=Written(id="a", text=row.answer, points=row.points, **own), facets=facets, words=words,
            view=ItemView(heading=f"Answer · {row.title}", texts=texts, thread=thread),
        )
    facets_listed = []
    for axis in plan.axes:
        # `fit` lists every value a row carries in the plan, so only an example without the tag adds a value here.
        unset = (UNSET,) if UNSET in seen.get(axis.name, ()) and UNSET not in axis.values else ()
        facets_listed.append(Facet(name=axis.name, label=axis.name, values=(*axis.values, *unset), editable=True))
    for name in checks:
        facets_listed.append(Facet(name=name, label=name, values=("yes", "no")))
    for name in DERIVED:
        values = [value for value, _ in seen.get(name, Counter()).most_common()]
        if len(values) > 1:
            facets_listed.append(Facet(name=name, label=label(name), values=tuple(values)))
    reasons = Counter(SAME_FACT if row.same else row.why for row in rows if row.status == "out")
    funnel = {"episodes": len(rows), "admitted": sum(row.status == "in" for row in rows),
              "rejected": sum(row.status == "out" for row in rows), **reasons}
    return Pool(fingerprint=fingerprint, spec=spec, items=items,
                facets={"case": (), "claim": tuple(facets_listed), "draft": ()}, funnel=funnel)


def _superseded(item: Item) -> bool:
    return (item.mined, item.mined_why) == ("out", SUPERSEDED)


def broken_carry(old: Pool, new: Pool, judged: Collection[ItemKey]) -> list[ItemKey]:
    """Judged keys that are missing or differ in the new pool. Must be empty.

    Check facets and tags added since may differ. So may the default of an item that is SUPERSEDED in either pool:
    which row of a family is live changes with a landing and with an undo, and the judged text does not.
    """
    fixed = {*old.spec.label.choices(), *DERIVED}
    broken = []
    for key in judged:
        before = old.items.get(key)
        if before is None:
            continue
        after = new.items.get(key)
        apart: dict[str, object] = {"facets": {}}
        if after is not None and (_superseded(before) or _superseded(after)):
            apart |= {"mined": "out", "mined_why": SUPERSEDED}
        same = after is not None and after.model_copy(update=apart) == before.model_copy(update=apart)
        if not same or any(before.facets.get(name) != after.facets.get(name) for name in fixed if name in before.facets):
            broken.append(key)
    return broken


def rule(terms: Sequence[Term], edits: Mapping[str, str], because: str) -> Rule:
    """A rule on answers with the id the engine's own ladder gives the same rule, so adding it twice is one rule."""
    when = tuple(sorted(terms, key=lambda t: t.facet))
    effect = "edit" if edits else "out"
    body = json.dumps(("claim", [t.model_dump() for t in when], effect, dict(edits)), sort_keys=True, separators=(",", ":"))
    return Rule(id="r-" + hashlib.sha256(body.encode()).hexdigest()[:10], kind="claim", when=when, effect=effect,
                edits=dict(edits), because=because)


def covers(broad: Rule, narrow: Rule) -> bool:
    """Every item `narrow` matches, `broad` matches too, with the same effect."""
    if (broad.kind, broad.effect, broad.edits) != (narrow.kind, narrow.effect, narrow.edits):
        return False
    values = {t.facet: set(t.values) for t in narrow.when}
    return all(t.facet in values and values[t.facet] <= set(t.values) for t in broad.when)


def sentence(r: Rule) -> str:
    condition = " and ".join(f"{label(t.facet)} is {' or '.join(t.values)}" for t in r.when)
    if r.edits:
        return f"Set {' and '.join(f'{k} to {v}' for k, v in r.edits.items())} on every answer where {condition}"
    return f"Leave out every answer where {condition}"


def applies(r: Rule, item: Item) -> bool:
    """The engine's own test of a rule against an item."""
    return item.kind == r.kind and all(
        any(word in item.words for word in term.values) if term.facet == "mentions"
        else item.facets.get(term.facet) in term.values for term in r.when)


def hold(row: Example, item: Item, waiting: Iterable[Rule], active: Iterable[Rule]) -> Example:
    """A candidate that a waiting leave-out lesson matches is left out, with that lesson as the reason. Invariant L.

    The engine takes no rule that matches one item, so a waiting lesson cannot leave its first match out by itself.
    The answer item of a row can always be kept, so one judgement puts the example in the set. A candidate that an
    active lesson leaves out is left to the engine.
    """
    if row.status == "out" or any(r.effect == "out" and applies(r, item) for r in active):
        return row
    lesson = next((r for r in waiting if r.effect == "out" and applies(r, item)), None)
    if lesson is None:
        return row
    return row.model_copy(update={"status": "out", "why": sentence(lesson), "detail": HELD})


def checks_used(rules: Iterable[Rule], names: Collection[str]) -> set[str]:
    return {t.facet for r in rules for t in r.when if t.facet in names}


def in_use(plan: Plan, rules: Iterable[Rule]) -> tuple[Check, ...]:
    """The plan's checks that an active or a waiting lesson names. A check whose last lesson was retired asks nothing."""
    used = checks_used([*rules, *(lesson.rule for lesson in plan.waiting)], {check.name for check in plan.checks})
    return tuple(check for check in plan.checks if check.name in used)


def _clip(text: str, size: int = LINE) -> str:
    text = " ".join(text.split())
    return text if len(text) <= size else text[:size - 1].rstrip() + "…"


def plan_lines(plan: Plan) -> list[str]:
    lines = [f"Task: {plan.task}"]
    for label, text in (("Questions", plan.input_style), ("Answers", plan.answer_style), ("Guidance", plan.guidance)):
        if text.strip():
            lines.append(f"{label}: {text}")
    lines.extend(f"Tag {axis.name}: {', '.join(axis.values)}" for axis in plan.axes)
    return [" ".join(line.split()) for line in lines]


def _is_name(text: str) -> bool:
    return bool(text) and text == text.strip() and len(text) <= NAME_CHARS and "\n" not in text


def plan_problem(plan: Plan) -> str | None:
    """Why a plan cannot be used, in one sentence, or None. The bounds here keep the brief within BRIEF_CHARS."""
    if not plan.task.strip():
        return "Say what the evaluated system is asked to do."
    for label, text in (("task", plan.task), ("question style", plan.input_style), ("answer style", plan.answer_style),
                        ("guidance", plan.guidance)):
        if len(text) > FIELD_CHARS:
            return f"Keep the {label} under {FIELD_CHARS} characters."
    names = [axis.name for axis in plan.axes] + [check.name for check in plan.checks]
    for name in names:
        if not _is_name(name):
            return f"Give every tag and check a name of at most {NAME_CHARS} characters."
        if name in RESERVED:
            return f"Choose another name than “{name}”. The workbench uses it."
    if len(set(names)) != len(names):
        return "Give every tag and check its own name."
    for axis in plan.axes:
        if len(set(axis.values)) != len(axis.values):
            return f"List each value of {axis.name} once."
        if not all(_is_name(v) for v in axis.values):
            return f"Give every value of {axis.name} a name of at most {NAME_CHARS} characters."
    if sum(len(line) + 1 for line in plan_lines(plan)) > PLAN_CHARS:
        return f"Shorten the plan. Its lines together must stay under {PLAN_CHARS} characters."
    return None


def brief(plan: Plan, rules: Sequence[RuleView], prefs: Sequence[Pref] = ()) -> tuple[BriefLine, ...]:
    """What the model is told as standing instructions: plan, lesson, waiting, check and preference lines.

    At most MAX_RULES lesson lines (active first, then waiting) and MAX_CHECKS check lines. Raises ValueError over
    BRIEF_CHARS, which a plan that passed `plan_problem` cannot reach. `prefs` is oldest first. The newest MAX_PREFS
    are told, and only while they fit under BRIEF_CHARS, so a preference never pushes the brief over its bound.
    """
    lines = [BriefLine(say=line, source="plan") for line in plan_lines(plan)]
    active = list(rules)[:MAX_RULES]
    for shown in active:
        because = f" Because: {shown.rule.because}" if shown.rule.because else ""
        lines.append(BriefLine(say=_clip(f"Lesson: {shown.say}.{because}"), source=f"rule:{shown.rule.id}"))
    for lesson in plan.waiting[:MAX_RULES - len(active)]:
        lines.append(BriefLine(say=_clip(f"Lesson: {sentence(lesson.rule)}. Because: {lesson.note.text}"),
                               source="waiting", note=lesson.note))
    used = checks_used([v.rule for v in active] + [w.rule for w in plan.waiting], {c.name for c in plan.checks})
    for check in [c for c in plan.checks if c.name in used][:MAX_CHECKS]:
        good = "no" if check.bad == "yes" else "yes"
        lines.append(BriefLine(say=_clip(f"Check {check.name}: {check.question} The answer must be {good}."),
                               source=f"check:{check.name}", note=check.note))
    size = sum(len(line.say) + 1 for line in lines)
    if size > BRIEF_CHARS:
        raise ValueError(f"The brief is over {BRIEF_CHARS} characters.")
    told: list[BriefLine] = []
    for pref in reversed(list(prefs)[-MAX_PREFS:]):
        line = BriefLine(say=" ".join(f"Preference: {pref.say}".split()), source=f"pref:{pref.id}")
        if size + len(line.say) + 1 > BRIEF_CHARS:
            break
        size += len(line.say) + 1
        told.insert(0, line)
    return (*lines, *told)


def tag_named(column: str, names: Iterable[str]) -> str | None:
    """The tag of the plan that a file column names: the same name, or the only tag that differs in case alone."""
    names = list(names)
    if column in names:
        return column
    close = [name for name in names if name.casefold() == column.strip().casefold()]
    return close[0] if len(close) == 1 else None


def fit(plan: Plan, offered: Plan, rows: Iterable[Example]) -> tuple[Plan, list[Example]]:
    """The plan with the tags and values that accepted rows carry, and those rows with only the tags the plan has.

    A tag or a value is never removed. Every value a row keeps is listed in the plan, so the plan, the pool and the
    prompt show one vocabulary. Raises Unfit for a value that is no name, and for a tag that would pass MAX_VALUES.
    """
    rows = list(rows)
    axes = {axis.name: list(axis.values) for axis in plan.axes}
    for axis in offered.axes:
        if axis.name not in axes and len(axes) < MAX_AXES and any(axis.name in row.tags for row in rows):
            axes[axis.name] = list(axis.values)
    kept = [row.model_copy(update={"tags": {name: value for name, value in row.tags.items() if name in axes}})
            for row in rows]
    for row in kept:
        for name, value in row.tags.items():
            if value in axes[name]:
                continue
            if not _is_name(value):
                raise Unfit(f"The tag {name} has a value that is not one line of at most {NAME_CHARS} characters: "
                            f"“{_clip(value, NAME_CHARS)}”. Shorten it, or set that column of the file to ignore.")
            axes[name].append(value)
    for name, values in axes.items():
        if len(values) > MAX_VALUES:
            raise Unfit(f"These examples would give the tag {name} {len(values)} values, and a tag can have at most "
                        f"{MAX_VALUES}. Leave that part out, or set that column of the file to ignore.")
    grown = plan.model_copy(update={"axes": tuple(Axis(name=name, values=tuple(values)) for name, values in axes.items())})
    return grown, kept


def passages(files: Sequence[tuple[str, str]]) -> dict[str, str]:
    """Material split into passages of about PASSAGE_CHARS, at paragraph ends. `files` is (file id, text)."""
    result = {}
    for file_id, text in files:
        chunk, n = "", 0
        for paragraph in [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()] or [text.strip()]:
            while len(paragraph) > PASSAGE_CHARS:
                if chunk:
                    n += 1
                    result[f"{file_id}-{n}"] = chunk
                    chunk = ""
                n += 1
                result[f"{file_id}-{n}"], paragraph = paragraph[:PASSAGE_CHARS], paragraph[PASSAGE_CHARS:]
            if chunk and len(chunk) + len(paragraph) + 2 > PASSAGE_CHARS:
                n += 1
                result[f"{file_id}-{n}"] = chunk
                chunk = ""
            chunk = f"{chunk}\n\n{paragraph}" if chunk else paragraph
        if chunk:
            result[f"{file_id}-{n + 1}"] = chunk
    return result


def pick(all_passages: Mapping[str, str], about: str, limit: int = MATERIAL_CHARS) -> dict[str, str]:
    """The passages that share the most words with `about`, up to `limit` characters, in their own order."""
    wanted = _words(about)
    ranked = sorted(all_passages, key=lambda key: -len(wanted & _words(all_passages[key])))
    chosen, size = set(), 0
    for key in ranked:
        if size + len(all_passages[key]) > limit:
            continue
        chosen.add(key)
        size += len(all_passages[key])
    return {key: text for key, text in all_passages.items() if key in chosen}


def judged(entries: Sequence[Entry]) -> dict[str, Decision]:
    """Each example with a judgement: "out" when the expert's latest call on any of its parts is out, else "in"."""
    latest: dict[ItemKey, Decision] = {}
    for entry in entries:
        for j in entry.change.judgements:
            latest[j.item] = j.decision
    result: dict[str, Decision] = {}
    for key, decision in latest.items():
        name = example_of(key)
        result[name] = "out" if "out" in (decision, result.get(name)) else "in"
    return result


def note_id(note: NoteRef) -> tuple[int, int]:
    """What names one note. Two notes of one change can hold the same words about the same item."""
    return note.seq, note.nth


def notes(entries: Sequence[Entry], titles: Mapping[str, str]) -> list[tuple[NoteRef, bool]]:
    """Every note of the log in order, each with whether it stands.

    The words of a judgement stand until the expert judges the same item again. A landing's own change is not the
    expert's: it takes a keep back because the text moved on, and says nothing about the words. A whole-set note
    always stands.
    """
    standing: dict[ItemKey, int] = {}
    for entry in entries:
        if entry.change.id.startswith(LANDING):
            continue
        for j in entry.change.judgements:
            standing[j.item] = entry.seq
    found = []
    for entry in entries:
        said = [(j.text, j.item, standing.get(j.item) == entry.seq) for j in entry.change.judgements]
        said += [(r.text if r.kind == "note" else "", r.about, True) for r in entry.change.requests]
        for nth, (text, item, stands) in enumerate(said):
            if text.strip():
                found.append((NoteRef(seq=entry.seq, on_version=entry.on_version, text=text, item=item, nth=nth,
                                      title=titles.get(example_of(item), "") if item else ""), stands))
    return found


def read_to(read_through: int, read_within: int | None) -> tuple[int, float]:
    """How far a revision read, as a value that orders. `read_within` None means all of change `read_through`."""
    return read_through, math.inf if read_within is None else read_within


def unread(found: Sequence[tuple[NoteRef, bool]], read_through: int, read_within: int | None) -> list[tuple[NoteRef, bool]]:
    """The notes after the place a revision read to."""
    return [(note, stands) for note, stands in found if note_id(note) > read_to(read_through, read_within)]


def batch(
    waiting: Sequence[tuple[NoteRef, bool]], limit: int, end: int,
) -> tuple[list[tuple[NoteRef, bool]], int, int | None]:
    """The notes one job reads, and the place that reads to: at most `limit` notes that stand.

    The cut is between two changes. Only a change that holds more than `limit` such notes is cut inside. `end` is
    the newest change of the log.
    """
    taken: list[tuple[NoteRef, bool]] = []
    count = 0
    for seq, group in itertools.groupby(waiting, key=lambda one: one[0].seq):
        notes_of = list(group)
        standing = sum(stands for _, stands in notes_of)
        if count + standing <= limit:
            taken += notes_of
            count += standing
            continue
        if count:
            return taken, taken[-1][0].seq, None
        for note, stands in notes_of:
            if stands and count == limit:
                break
            taken.append((note, stands))
            count += stands
        return taken, seq, taken[-1][0].nth
    return taken, end, None


def adopt(plan: Plan, incoming: Sequence[Example], have: Collection[str]) -> tuple[Plan, list[Example]]:
    """Imported rows the set does not hold yet, and the plan with their tag columns as tags.

    A column becomes a tag while the plan has room and the column has 2 to MAX_VALUES values. A row keeps only the
    tags the plan has.
    """
    fresh = list({row.id: row for row in incoming if row.id not in have}.values())
    axes = {axis.name: axis.values for axis in plan.axes}
    columns: dict[str, dict[str, None]] = {}
    for row in fresh:
        for name, value in row.tags.items():
            columns.setdefault(name, {})[value] = None
    for name, values in columns.items():
        usable = name not in RESERVED and all(_is_name(text) for text in (name, *values))
        if name not in axes and usable and len(axes) < MAX_AXES and 2 <= len(values) <= MAX_VALUES:
            axes[name] = tuple(values)
    grown = plan.model_copy(update={"axes": tuple(Axis(name=name, values=values) for name, values in axes.items())})
    rows = [row.model_copy(update={"tags": {k: v for k, v in row.tags.items() if k in axes}}) for row in fresh]
    return grown, rows


# ---------------------------------------------------------------- the stream


Call = tuple[int, Decision, Mapping[str, str]]
"""The seq, the decision and the tag corrections of the latest judgement of one item."""


class Swap(Frozen):
    """What one landing did to one family: the row that was live before it, and the row that is live after it."""

    family: str
    how: Literal["edited", "rewritten", "added", "restored", "dropped", "undone"]
    old: str | None = None
    """The row that was live. None for an added example."""
    new: str | None = None
    """The row that is live now. None when an undo took an added example away."""
    gone: Example | None = None
    """The old row as it was, when the landing took it out of the ledger or changed it. An undo puts it back."""
    unkept: ItemKey | None = None
    """The item of the old row that held the expert's keep. The landing's change judges it out when it is the answer."""
    rekept: ItemKey | None = None
    """On an undo: the item whose keep the undone landing took back. The undo's change judges it in again."""
    tags: dict[str, str] = {}
    """The tag corrections of the keep in `unkept`. An undo gives them back with the keep in `rekept`."""
    retag: dict[str, str] = {}
    """On a restored row: the tag corrections its new keep carries, so the row keeps the tags the expert saw."""


class Landed(Frozen):
    """One landing, as a fact of the revision it made. No status is stored beside it.

    An instruction is landed when a revision the log reached names it here, and undone when a later one names it
    in `undoes`.
    """

    by: str
    """`edit:<Edit.by>`, the id of an instruction, or `undo:<by>`."""
    typed: bool = False
    """The expert typed the new text. Only then the landing's change judges it in."""
    swaps: tuple[Swap, ...] = ()
    skipped: int = 0
    """Families it left as they were, because they changed after its author saw them."""
    undoes: str | None = None
    """On an undo: the `by` of the landing it took back."""
    kept: int = 0
    """On an undo: added examples that stay, because the expert judged them since."""


class Result(Frozen):
    """What one author hands to a landing: text the expert typed, or what the model made of one instruction."""

    by: str
    typed: bool = False
    family: str | None = None
    """The one family it may change: an edit, and an instruction about one example. None: the whole set."""
    every: bool = False
    """An instruction for the whole set that covers every example, so the model may rewrite or drop them."""
    text: str = ""
    """The instruction's words, for the reason of a dropped example."""
    rows: tuple[Example, ...] = ()
    """A row with `replaces` takes the place of that row. A row without it is a new example."""
    dropped: tuple[str, ...] = ()
    saw: tuple[int, int] | None = None
    """`Draft.saw` of a model's result. None for text the expert typed, which lands on the row they had open."""


def calls(entries: Sequence[Entry]) -> dict[ItemKey, Call]:
    """Each judged item with the seq and the decision of its latest judgement."""
    latest: dict[ItemKey, Call] = {}
    for entry in entries:
        for j in entry.change.judgements:
            latest[j.item] = (entry.seq, j.decision, j.edits)
    return latest


def by_landing(entries: Sequence[Entry]) -> set[ItemKey]:
    """The items whose latest judgement a landing wrote. Every other judged item has the expert's own word."""
    latest: dict[ItemKey, bool] = {}
    for entry in entries:
        for j in entry.change.judgements:
            latest[j.item] = entry.change.id.startswith(LANDING)
    return {key for key, landing in latest.items() if landing}


def live(rows: Iterable[Example], history: Collection[str] = ()) -> dict[str, Example]:
    """family -> its live row, in the order the families first appear in the ledger.

    The live row is the last row of the family that `history` does not hide. A revision from before the stream
    has no history: there a rewrite follows the row it replaced, so the rule gives the rewrite.
    """
    found: dict[str, Example | None] = {}
    for row in rows:
        found.setdefault(row.family, None)
        if row.id not in history:
            found[row.family] = row
    return {family: row for family, row in found.items() if row is not None}


def not_live(rows: Sequence[Example], history: Collection[str]) -> set[str]:
    """Every row that is not the live row of its family. `history` alone does not list the rows a rewrite from
    before the stream replaced."""
    shown = {row.id for row in live(rows, history).values()}
    return {row.id for row in rows if row.id not in shown}


def _judged(name: str, judged: Mapping[ItemKey, Call]) -> bool:
    return case_key(name) in judged or answer_key(name) in judged


def _retire(row: Example, judged: Mapping[ItemKey, Call]) -> tuple[bool, ItemKey | None]:
    """Whether a row that stops being live stays in the ledger, and the item whose keep goes with it.

    A row with a judgement stays, byte for byte, so the judgement keeps its text (invariant C). A row the expert
    kept would still be in the set, so its keep is taken back: on the answer, or on the example when only that
    was judged.
    """
    case, answer = judged.get(case_key(row.id)), judged.get(answer_key(row.id))
    if case is None and answer is None:
        return False, None
    if answer is not None:
        return True, answer_key(row.id) if answer[1] == "in" else None
    return True, case_key(row.id) if case[1] == "in" else None


def _text(row: Example) -> tuple[str, str, str, tuple[str, ...]]:
    return row.title, row.input, row.answer, row.points


def _apart(row: Example, others: Iterable[Example]) -> Example:
    """A new example whose question is nearly the same as another's is left out, as `revise` leaves it out at an offer."""
    if row.status == "in" and any(other.status == "in" and not (other.kept and row.kept) and near(other.input, row.input)
                                  for other in others):
        return row.model_copy(update={"status": "out", "why": "near-duplicate",
                                      "detail": "Its question is nearly the same as another example's."})
    return row


def edited_id(title: str, input: str, answer: str, points: Sequence[str], family: str, taken: Collection[str]) -> str:
    """The id of text the expert typed. The hash of the text, as for any example, while no row holds that id.

    A change of the title alone gives the same hash, and a row the expert judged keeps its id. Then the title and
    the family go into the hash as well.
    """
    name = example_id(input, answer, points)
    if name not in taken:
        return name
    body = json.dumps([input, answer, list(points), title, family], ensure_ascii=False, separators=(",", ":"))
    return "x-" + hashlib.sha256(body.encode()).hexdigest()[:12]


def edited(
    row: Example, title: str, input: str, answer: str, points: Sequence[str], *, tags: Mapping[str, str],
    checks: Iterable[str], taken: Collection[str], born: int, at: datetime,
) -> Example:
    """The row for text the expert typed over `row`. `tags` are the tags `row` has in effect.

    No check answer is made up: each check in use is unanswered, so `settle` leaves the row out as not checked, and
    the keep that the edit's own change writes puts it in the set.
    """
    return Example(
        id=edited_id(title, input, answer, points, row.family, taken), title=title, input=input, answer=answer,
        points=tuple(points), tags=dict(tags),
        unanswered={name: f"You edited this example, so the check “{name}” has no answer yet." for name in checks},
        origin="edited", born=born, family=row.family, at=at, replaces=row.id)


def _moved(result: Result, old: Example, judged: Mapping[ItemKey, Call], touched: Mapping[str, int]) -> bool:
    """The expert judged this row, or a landing changed its family, after the model's instruction saw it.

    The row's id alone does not say so: a judgement leaves the id as it is, and an edit that is taken back
    brings the old id back.
    """
    if result.saw is None:
        return False
    seq, revision = result.saw
    return touched.get(old.family, -1) > revision or any(
        judged[key][0] > seq for key in (case_key(old.id), answer_key(old.id)) if key in judged)


def land(
    rows: Sequence[Example], history: Collection[str], judged: Mapping[ItemKey, Call], results: Sequence[Result],
    busy: Collection[str] = (), touched: Mapping[str, int] | None = None,
) -> tuple[tuple[Example, ...], tuple[str, ...], tuple[Landed, ...]]:
    """The rows and the hidden rows after these results landed, oldest result first, and one record per result.

    A result changes a family only when its author saw the family's live row, so a later result never overwrites
    an earlier one, and an edit wins over a model that still worked on the old text (invariants O and S). `busy`
    holds the families an instruction about one example still works on: a result for the whole set leaves them.
    `touched` maps a family to the newest revision in which a landing changed it: with `Result.saw`, a model's
    result leaves a family the expert judged, edited or put back while the model worked.
    A result changes only what its scope covers, and a model never takes out an example the expert judged
    (invariant A). A record with no swap changed nothing.
    """
    touched = touched or {}
    ledger = list(rows)
    hidden = not_live(ledger, history)
    landed = []
    for result in results:
        swaps: list[Swap] = []
        skipped = 0
        whole = result.family is None
        for new in result.rows:
            now = live(ledger, hidden)
            held = {row.id for row in ledger}
            if new.replaces is None:
                if whole and not result.typed and new.id not in held and new.family not in now:
                    ledger.append(_apart(new, now.values()))
                    swaps.append(Swap(family=new.family, how="added", new=new.id))
                continue
            if (whole and not result.every) or (not whole and result.family != new.family):
                continue
            old = now.get(new.family)
            if old is None or old.id != new.replaces or (whole and new.family in busy):
                skipped += 1
                continue
            if _moved(result, old, judged, touched):
                skipped += 1
                continue
            back = None
            if result.typed:
                back = next((row for row in ledger if row.family == new.family and row.id in hidden
                             and _text(row) == _text(new)), None)
            if back is None and new.id in held:
                skipped += 1
                continue
            stays, unkept = _retire(old, judged)
            at = ledger.index(old)
            if back is None:
                ledger.insert(at + 1, new)
            else:
                hidden.discard(back.id)
            if stays:
                hidden.add(old.id)
            else:
                ledger.remove(old)
            how = "restored" if back is not None else "edited" if result.typed else "rewritten"
            retag = {name: value for name, value in new.tags.items() if back.tags.get(name) != value} if back else {}
            swaps.append(Swap(family=new.family, how=how, old=old.id, new=(back or new).id, gone=None if stays else old,
                              unkept=unkept, tags=dict(judged[unkept][2]) if unkept else {}, retag=retag))
        for name in result.dropped if whole and result.every else ():
            row = next((row for row in live(ledger, hidden).values() if row.id == name), None)
            if row is None or row.family in busy or _moved(result, row, judged, touched):
                skipped += 1
                continue
            if _judged(name, judged) or row.status == "out":
                continue
            said = _clip(result.text)
            ledger[ledger.index(row)] = row.model_copy(update={
                "status": "out", "why": DROPPED, "detail": f"Your instruction left this example out: “{said}”"})
            swaps.append(Swap(family=row.family, how="dropped", old=name, new=name, gone=row))
        landed.append(Landed(by=result.by, typed=result.typed, swaps=tuple(swaps), skipped=skipped))
    return tuple(ledger), tuple(row.id for row in ledger if row.id in hidden), tuple(landed)


def can_undo(swap: Swap, now: Example | None, judged: Mapping[ItemKey, Call], held: Collection[str]) -> bool:
    """Whether an undo would take this swap back: its new row is still the live row of the family.

    An added or a dropped example that the expert judged since is theirs now, and stays. A row that left the
    ledger has no place to return to while another row holds its id. `held` is the id of every row of the ledger.
    The stream offers Undo by this, and `take_back` moves by it, so the two never disagree.
    """
    if now is None or now.id != swap.new:
        return False
    if swap.how in ("added", "dropped"):
        return not _judged(now.id, judged)
    return swap.gone is None or swap.gone.id not in held


def still_unkept(swap: Swap, now: Example | None, state: str) -> bool:
    """The keep this swap took back is still gone: its new row is live and waits in To check.

    `state` is where the stream shows that row. A row the expert judged has a call again, and a row that is out
    of the set waits for no check.
    """
    return swap.unkept is not None and now is not None and now.id == swap.new and state == "check"


def take_back(
    rows: Sequence[Example], history: Collection[str], judged: Mapping[ItemKey, Call], landing: Landed,
    landings: Collection[ItemKey],
) -> tuple[tuple[Example, ...], tuple[str, ...], Landed]:
    """The rows and the hidden rows after `landing` is undone, and the record of the undo.

    Only a family whose live row is still the one the landing made goes back. The row it replaced returns: from
    the hidden rows, or from the record when it had left the ledger. The new row goes the way any row goes that
    stops being live (`_retire`). A record with no swap took nothing back.

    `landings` is `by_landing` of the log. A keep comes back only while the "out" that took it is a landing's:
    where the expert judged the old row since, their word stands.
    """
    ledger = list(rows)
    hidden = not_live(ledger, history)
    swaps: list[Swap] = []
    stayed = kept = 0
    for swap in landing.swaps:
        now = live(ledger, hidden).get(swap.family)
        if not can_undo(swap, now, judged, {row.id for row in ledger}):
            if swap.how == "added" and now is not None and now.id == swap.new:
                kept += 1
            else:
                stayed += 1
            continue
        if swap.how == "added":
            ledger.remove(now)
            swaps.append(Swap(family=swap.family, how="undone", old=now.id, gone=now))
            continue
        if swap.how == "dropped":
            was = swap.gone or now
            ledger[ledger.index(now)] = now.model_copy(update={"status": was.status, "why": was.why, "detail": was.detail})
            swaps.append(Swap(family=swap.family, how="undone", old=now.id, new=now.id, gone=now))
            continue
        stays, unkept = _retire(now, judged)
        if swap.gone is not None:
            ledger.insert(ledger.index(now), swap.gone)
        else:
            hidden.discard(swap.old)
        if stays:
            hidden.add(now.id)
        else:
            ledger.remove(now)
        taken = swap.unkept in landings and judged.get(swap.unkept, (0, "in"))[1] == "out"
        rekept = swap.unkept if taken else None
        swaps.append(Swap(family=swap.family, how="undone", old=now.id, new=swap.old, gone=None if stays else now,
                          unkept=unkept, rekept=rekept, tags=swap.tags if rekept else {}))
    record = Landed(by=f"undo:{landing.by}", swaps=tuple(swaps), skipped=stayed, undoes=landing.by, kept=kept)
    return tuple(ledger), tuple(row.id for row in ledger if row.id in hidden), record


def landing_change(
    base: int, rebase: str | None, landed: Sequence[Landed], judged: Mapping[ItemKey, Call],
) -> Change | None:
    """The one engine change of a landing, or None when it has nothing to tell the engine.

    It moves the log to the new revision, takes back the keep of each kept answer that stopped being live, and gives
    back each keep an undo restores. It judges new text in only when the expert typed it (invariant T): a model's
    text waits for the expert, as any unjudged example does.
    """
    said: dict[ItemKey, Judgement] = {}

    def judge(key: ItemKey, decision: Decision, tags: Mapping[str, str] | None = None) -> None:
        said[key] = Judgement(item=key, decision=decision, edits=dict(tags or {}),
                              revises=judged[key][0] if key in judged else None)

    for one in landed:
        for swap in one.swaps:
            # A keep on the example alone needs no word: with its answer SUPERSEDED the example is out as empty.
            if swap.unkept and swap.unkept == answer_key(example_of(swap.unkept)):
                judge(swap.unkept, "out")
            if swap.rekept:
                judge(swap.rekept, "in", swap.tags)
            if one.typed and swap.new is not None:
                if judged.get(case_key(swap.new), (0, "out"))[1] != "in":
                    judge(case_key(swap.new), "in")
                if judged.get(answer_key(swap.new), (0, "out"))[1] != "in" or swap.retag:
                    judge(answer_key(swap.new), "in", swap.retag)
    if rebase is None and not said:
        return None
    body = json.dumps([rebase, base, [one.by for one in landed], sorted((key, j.decision) for key, j in said.items())])
    return Change(id=LANDING + hashlib.sha256(body.encode()).hexdigest()[:16], base=base, rebase=rebase,
                  judgements=tuple(said.values()))


def left_out(row: Example, case: Outcome, answer: Outcome, lessons: Mapping[str, str]) -> str:
    """Who left an example out and why, as one sentence. `lessons` maps a rule id to its sentence."""
    if "judgement" in (case.by, answer.by):
        return "You left this example out."
    rule = next((by[5:] for by in (case.by, answer.by) if by.startswith("rule:")), None)
    if rule is not None:
        return f"A lesson leaves it out: {lessons.get(rule, 'a lesson of the policy')}."
    return row.detail or (f"Left out: {row.why}." if row.why else "A check left this example out.")


def stream_rows(
    rows: Sequence[Example], history: Collection[str], judged: Mapping[ItemKey, Call], records: Sequence[Landed],
    decide: Callable[[ItemKey], Outcome], lessons: Mapping[str, str], words: Mapping[str, str],
    working: Mapping[str, Sequence[str]],
) -> tuple[StreamRow, ...]:
    """One row per family: its live example, where it stands, and the landing that made it.

    `records` is every landing the log reached, oldest first. `decide` is the engine's outcome of an item, so the
    stream never disagrees with the set. `words` maps an instruction to what the expert typed, and `working` maps
    a family to the instructions that work on it.
    """
    undone = {one.undoes for one in records if one.undoes}
    made: dict[str, tuple[Landed, Swap]] = {}
    for one in records:
        if one.undoes is None and one.by not in undone:
            made.update({swap.new: (one, swap) for swap in one.swaps if swap.new and swap.how != "dropped"})
    by_id = {row.id: row for row in rows}
    held = by_id.keys()
    shown = []
    for family, row in live(rows, history).items():
        case, answer = decide(case_key(row.id)), decide(answer_key(row.id))
        in_set = case.decision == "in" and not case.waiting
        state = "out" if not in_set else "kept" if _judged(row.id, judged) else "check"
        changed = None
        if row.id in made and made[row.id][1].family == family:
            one, swap = made[row.id]
            before = swap.gone or by_id.get(swap.old or "")
            if before is not None:
                # The keep that carried the old row's tag corrections is taken back, so they are read from the record.
                before = view(before.model_copy(update={"tags": {**before.tags, **swap.tags}}))
            changed = Changed(by=one.by, how=swap.how, say=words.get(one.by, ""), before=before,
                              undo=can_undo(swap, row, judged, held),
                              was_kept=still_unkept(swap, row, state))
        tags = {**row.tags, **answer.edits}
        shown.append(StreamRow(
            id=row.id, family=family, example=view(row.model_copy(update={"tags": tags})), state=state,
            why="" if in_set else left_out(row, case, answer, lessons), working=tuple(working.get(family, ())),
            changed=changed))
    return tuple(shown)
