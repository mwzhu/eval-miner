"""The workbench contract. Every type that crosses a module boundary or the wire lives here.

Wire JSON is `model_dump(mode="json")` of these types, with no renaming. The page, the server and
the core all read this one file. Change it only together with docs/workbench/DESIGN.md.

Vocabulary. An *item* is one thing an expert can judge: a case, a claim on a case, or a draft the
miner left out. A *judgement* is the expert's call on one item, "in" (suitable for the eval) or
"out". A *rule* generalizes judgements. It can leave items out or set an editable field. It can
never add an item. A *change* is the only write. An *outcome* is what the set does with an item.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from evalminer.cases import Case, Claim
from evalminer.spec import WorkflowSpec
from evalminer.timeline import ActorKind, Frozen

ItemKind = Literal["case", "claim", "draft"]
Decision = Literal["in", "out"]
Lane = Literal["spot", "audit", "cover", "leftout", "direct"]
"""Why a card was shown. spot: uniform sample of the set. audit: touched by a rule. cover: fills a
facet value nobody judged. leftout: something the miner left out. direct: the expert opened it."""

ItemKey = str
"""`case:<case_id>` | `claim:<episode_id>/<claim_id>` | `draft:<episode_id>/<draft_id>`. Stable across re-mines."""

MAX_RULES = 12
MAX_TERMS = 3
MAX_FACET_VALUES = 12
EXCEPTION_RATIO = 4
"""A rule may have at most one exception per this many confirming judgements."""
TRUST_TARGET = 0.9
OTHER = "other"
"""The facet value that stands for every value outside a facet's listed values."""


# ---------------------------------------------------------------- pool: what the miner saw


class Term(Frozen):
    """Matches an item when `item.facets[facet]` is one of `values`.

    The facet `mentions` is special: it matches when any of `values` is in `item.words`.
    """

    facet: str
    values: tuple[str, ...] = Field(min_length=1)


class Remark(Frozen):
    """One event of an evidence thread, for display."""

    actor: str
    actor_kind: ActorKind
    at: datetime
    body: str
    url: str | None = None
    unit: str | None = None
    anchor: str | None = None
    hunk: str | None = None


class ItemView(Frozen):
    """Display only. Never matched on."""

    heading: str
    texts: dict[str, str] = {}
    """label -> text, in display order."""
    links: tuple[str, ...] = ()
    thread: tuple[Remark, ...] = ()
    input: str | None = None
    """On case items: `exporter.render_input(case)`, what the evaluated model is given."""


class Item(Frozen):
    """One thing the expert can judge. Built only by `pool.build_pool`."""

    key: ItemKey
    kind: ItemKind
    episode_id: str
    card: ItemKey
    """The case item it is shown on. A left-out item with no case is its own card."""
    holders: tuple[ItemKey, ...] = ()
    """On a claim: the case items whose reference answer holds it."""
    claim_keys: tuple[ItemKey, ...] = ()
    """On a case: the reference answer in this holder's ledger order."""
    mined: Decision
    mined_why: str
    """The miner's reason, in its words. Empty when mined is "in"."""
    can_include: bool
    """True when "in" can ship now. False for a draft with no label text and for a gate-rejected case."""
    facets: dict[str, str]
    words: tuple[str, ...] = ()
    """Sorted distinct lower-case words of the item's own text, for the `mentions` facet."""
    claim: Claim | None = None
    case: Case | None = None
    view: ItemView


class Facet(Frozen):
    """A string attribute with few values. Rules and reason chips are built from facets only."""

    name: str
    label: str
    values: tuple[str, ...]
    editable: bool = False
    """True when a judgement or a rule may set it. Only plain-string fields of a claim are editable."""


class Pool(Frozen):
    fingerprint: str
    """sha256 over spec.lock.yaml, episodes.json and ledger.jsonl of the run."""
    spec: WorkflowSpec
    items: dict[ItemKey, Item]
    facets: dict[ItemKind, tuple[Facet, ...]]
    funnel: dict[str, int] = {}
    """Counts for display: episodes, and ledger rows by status and reason."""
    problems: tuple[str, ...] = ()
    """Things the import could not rebuild offline. Shown, never hidden."""


# ---------------------------------------------------------------- the log: what the expert said


class Judgement(Frozen):
    """The expert's call on one item. Never deleted. Replaced only by one whose `revises` names it."""

    item: ItemKey
    decision: Decision
    edits: dict[str, str] = {}
    """editable facet -> value. Only with decision "in"."""
    reasons: tuple[Term, ...] = ()
    """The reason chips the expert picked. Each is a term that is true of the item."""
    text: str = ""
    """The expert's words, stored exactly."""
    revises: int | None = None
    """seq of the entry holding the judgement this one replaces."""


class Rule(Frozen):
    """A generalization. It leaves items out or sets an editable field. It cannot add or name an item."""

    id: str
    """`r-` + the first 10 hex of sha256 over kind, when, effect and edits. Adding it twice is one rule."""
    kind: ItemKind
    when: tuple[Term, ...] = Field(min_length=1, max_length=MAX_TERMS)
    """A conjunction. One term per facet, sorted by facet name."""
    effect: Literal["out", "edit"]
    edits: dict[str, str] = {}
    because: str = ""


class Request(Frozen):
    """Feedback only a re-mine can apply."""

    id: str
    kind: Literal["actor", "note"]
    actor: str | None = None
    actor_kind: ActorKind | None = None
    text: str = ""
    about: ItemKey | None = None


class Change(Frozen):
    """The only write. One log line. Applied whole or refused whole."""

    id: str
    """Chosen by the client. Committing the same id twice returns the first receipt."""
    base: int
    """The seq the client saw. A commit on a stale base is refused."""
    judgements: tuple[Judgement, ...] = ()
    add_rules: tuple[Rule, ...] = ()
    retire_rules: tuple[str, ...] = ()
    requests: tuple[Request, ...] = ()
    rebase: str | None = None
    """A pool fingerprint to move the log onto."""
    export: bool = False


class Entry(Frozen):
    """One line of log.jsonl. Everything but `change` is stamped by the session, not sent by the page."""

    seq: int
    at: datetime
    reviewer: str
    on_version: int
    lane: Lane
    lanes: dict[ItemKey, Lane] = {}
    """Per-item lanes when one change spans several cards."""
    fingerprint: str | None = None
    """The pool on which this entry was made, including the first entry of a log."""
    change: Change
    prev: str
    """sha256 of the line before, or "" for the first."""


# ---------------------------------------------------------------- read models


class Outcome(Frozen):
    decision: Decision
    edits: dict[str, str] = {}
    by: str
    """`judgement` | `rule:<id>` | `mined` | `empty` (a case whose claims are all out)."""
    waiting: bool = False
    """Judged in, but it cannot ship until the miner runs again."""


class Row(Frozen):
    key: ItemKey
    kind: ItemKind
    heading: str
    outcome: Outcome
    facets: dict[str, str] = {}
    card: ItemKey
    ships: bool = True
    """Whether the item is in the exported set. A kept claim does not ship when every example it is on is left out."""


class Flip(Frozen):
    key: ItemKey
    heading: str
    before: Outcome
    after: Outcome
    ships: tuple[bool, bool]
    """Before and after: whether the item is in the exported set."""


class RuleException(Frozen):
    """A judgement a rule disagrees with. The judgement wins, unless `stands` is False."""

    row: Row
    rule: str
    stands: bool = True
    """False for an example the expert kept when the rule leaves out every claim it still had: it leaves the set."""
    judged: Judgement
    seq: int
    on_version: int
    at: datetime
    reviewer: str


class Proposal(Frozen):
    """A change the expert can apply with one click, with its blast radius."""

    id: str
    say: str
    """One plain sentence, built from facet labels."""
    change: Change
    flips: int
    """Unjudged items whose outcome would change."""
    cases_emptied: int
    """Unjudged examples that end empty. They are among `flips`."""
    kept_emptied: int = 0
    """Examples the expert kept that end empty and leave the set. They are not among `flips`."""
    cases_returned: int = 0
    """Unjudged examples that were empty and return to the set. They are among `flips`."""
    confirms: int
    """Earlier judgements that agree."""
    exceptions: tuple[RuleException, ...] = ()
    """Earlier judgements that disagree. They stay as judged."""
    sample: tuple[Row, ...] = ()
    revises: tuple[RuleException, ...] = ()
    """Earlier judgements this change replaces. The page names each one before the expert applies it."""


class Refusal(Frozen):
    reason: Literal[
        "stale", "unknown_item", "revision", "clash", "no_effect", "budget", "born_contested", "contested", "invalid"
    ]
    say: str
    items: tuple[ItemKey, ...] = ()
    ways_out: tuple[Proposal, ...] = ()
    """Every refusal says what the expert can do instead."""


class Refused(Exception):
    def __init__(self, refusal: Refusal) -> None:
        super().__init__(refusal.say)
        self.refusal = refusal


class Diff(Frozen):
    base: int
    flips: tuple[Flip, ...] = ()
    cases_in: tuple[int, int]
    """Before and after."""
    claims_in: tuple[int, int]
    exceptions: tuple[RuleException, ...] = ()
    orphans: tuple[Row, ...] = ()
    rebase: str | None = None
    """Target fingerprint to send in Change.rebase when reviewing a changed run."""
    rulings_met: tuple[Row, ...] = ()
    """Previously waiting items that the new run included, directly or through a cited draft."""
    dropped_rules: tuple[str, ...] = ()
    """Rules removed because another rule implies them."""
    edits_dropped: tuple[Row, ...] = ()
    """Judged items that lost a correction on a rebase: the new run does not offer that value for that field."""
    rewritten: tuple[Row, ...] = ()
    """On a rebase: items in the set before or after that the two runs mined differently, or list differently."""
    refused: Refusal | None = None


class Chip(Frozen):
    term: Term
    say: str


class Mined(Frozen):
    decision: Decision
    why: str


class Judged(Frozen):
    judgement: Judgement
    seq: int
    on_version: int
    reviewer: str
    at: datetime


class Part(Frozen):
    """One item on a card."""

    key: ItemKey
    kind: ItemKind
    outcome: Outcome
    mined: Mined
    judged: Judged | None = None
    view: ItemView
    fields: dict[str, str] = {}
    """Current values of the editable facets, with edits applied."""
    editable: dict[str, tuple[str, ...]] = {}
    """editable facet -> allowed values."""
    chips: tuple[Chip, ...] = ()
    can_include: bool = True
    ships: bool = True


class Card(Frozen):
    """One example: the case, then its claims, then the candidates the miner left out of it."""

    key: ItemKey
    lane: Lane
    why: str
    """One line: why the expert is seeing this card."""
    title: str
    url: str | None = None
    input: str | None = None
    parts: tuple[Part, ...]


class Sample(Frozen):
    n: int
    yes: int


class Health(Frozen):
    trust: float
    """(J + p * U) / N. See DESIGN.md."""
    target: float = TRUST_TARGET
    ready: bool
    cases_in: int
    claims_in: int
    judged: int
    """Cases in the set whose every part has a judgement."""
    spot: Sample
    """Spot cards judged since the rule set last changed. yes = kept unchanged."""
    missed: Sample
    """Left-out cards judged. yes = the expert wanted it in."""
    rules: int
    rule_budget: int = MAX_RULES
    special_cases: int
    contested: int
    waiting: int
    requests: int


class Batch(Frozen):
    seq: int
    version: int
    cards: tuple[Card, ...]
    health: Health


class RuleView(Frozen):
    rule: Rule
    say: str
    decides: int
    """Items whose outcome this rule sets right now."""
    confirms: int
    exceptions: tuple[RuleException, ...] = ()
    contested: bool = False
    added_seq: int
    added_by: str


class OneOffs(Frozen):
    reason: str
    rows: tuple[Row, ...]


class Contest(Frozen):
    rule: Rule
    say: str
    confirms: int
    exceptions: tuple[RuleException, ...]
    ways_out: tuple[Proposal, ...]


class Policy(Frozen):
    rules: tuple[RuleView, ...] = ()
    one_offs: tuple[OneOffs, ...] = ()
    """Judgements that change an outcome and that no rule explains, grouped by reason."""
    tidy: tuple[Proposal, ...] = ()
    contests: tuple[Contest, ...] = ()
    waiting: tuple[Row, ...] = ()
    requests: tuple[Request, ...] = ()


class ExportInfo(Frozen):
    """`claims` counts each claim once, as the header does. `listed` counts the answers the files hold.

    A claim that belongs to two exported examples is written under both, so `listed` can be larger.
    """

    dir: str
    files: dict[str, str]
    cases: int
    claims: int
    listed: int


class Receipt(Frozen):
    seq: int
    version: int
    diff: Diff
    suggestions: tuple[Proposal, ...] = ()
    contests: tuple[Contest, ...] = ()
    health: Health
    export: ExportInfo | None = None


class Ruling(Frozen):
    item: ItemKey
    heading: str
    mined_why: str
    text: str


class Handoff(Frozen):
    spec_next: str | None = None
    """Path of the patched spec, when there is an actor request."""
    rulings: tuple[Ruling, ...] = ()
    actors: dict[str, ActorKind] = {}
    notes: tuple[str, ...] = ()
    command: str = ""
    """The miner command the owner runs next."""


class Page(Frozen):
    total: int
    rows: tuple[Row, ...]


class VersionInfo(Frozen):
    version: int
    seq: int
    at: datetime | None
    reviewer: str
    summary: str
    cases_in: int
    claims_in: int
    trust: float


class StateView(Frozen):
    run: str
    spec_name: str
    reviewer: str
    seq: int
    version: int
    health: Health
    facets: dict[ItemKind, tuple[Facet, ...]]
    funnel: dict[str, int] = {}
    problems: tuple[str, ...] = ()
    rebase: Diff | None = None
    """Set when the run changed under the log. The page shows it before anything else."""
    model: str | None = None
    """Name of the connected model command, or None. Nothing in the core needs one."""
