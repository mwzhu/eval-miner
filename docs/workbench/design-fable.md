# Eval workbench: design candidate "fable"

## Problem

An expert who does not write code must turn a mined run into a set they trust, five examples at a time, with no model on the machine. Each
judgement must hold until the expert changes it on purpose, and it must spread to similar items without the feedback becoming a long list of
exceptions. The two goals pull against each other: a generalization overwrites, a pin piles up. Constraints from the code: the ledger holds claims
and drop reasons but no `Case` and no thread text, so the pool is rebuilt from the episode cache (`mining.drafts`, `build_case`, `source.pin`).
`Admitted` refuses a non-control case with no claims. Claim ids hash the cited draft ids and case ids are `episode--state`, so both survive a
re-mine. A dropped draft has no label text, so only the miner can add it. Export goes through `Exporter.write`. No code may name one workflow's fields.

## Usage (caller's view)

What the expert does:

1. `evalminer workbench runs/x --reviewer dana`, then opens `http://127.0.0.1:8765`. The Review screen shows the version, one trust number, five cards.
2. A card shows the input exactly as the evaluated model gets it, the reference answer (the claims), and the candidates the miner left out with the
   miner's reason. Every part has two buttons, **Keep in set** and **Leave out**. Enumerated fields are dropdowns. Each card has one text box.
3. Dana clicks Leave out on a finding and types "style, not a defect". The judgement is on disk before the page answers. Under the finding she sees
   reason chips built from its own attributes ("category is design_slop", "raised by reviewbot") and a ladder: "Just this one (done)", "Also 3
   unreviewed: category is design_slop and raised by reviewbot", "Also 11 unreviewed: category is design_slop". Each rung shows the items that
   change, the examples that become empty, the earlier judgements that agree or disagree, and five samples.
4. She picks a rung, reads the preview, clicks Apply. That is a new dataset version. The next batch holds two of the 11 as a check.
5. When a change touches an item she judged before, she sees that judgement and picks: keep it as an exception, narrow the rule, or change it.
6. On a left-out candidate she clicks Keep in set. It shows "waiting for the miner" and goes in the hand-off. When trust passes the target, she exports.

What the server calls. There is one write method:

```python
wb = open_workbench(run_dir, reviewer="dana")       # build or load the pool, replay the log through core.step
batch = wb.batch(k=5)                               # GET /api/batch
receipt = wb.commit(Change(id=uuid4().hex, base=batch.seq, verdicts=(
    Verdict(item=key, decision="out", text="style, not a defect"),)))   # durable before it returns
rung = receipt.suggestions[1]                       # "Leave out every finding where category is design_slop", flips=11
diff = wb.preview(rung.change)                      # POST /api/preview: what the expert confirms
wb.commit(rung.change)                              # POST /api/commit: new version, or Refused -> 409 with ways_out
wb.commit(Change(id=uuid4().hex, base=wb.seq, export=True))   # Exporter.write(core.admitted(pool, state), ...)
```

## Shape

The dataset is a pure function, `decide(pool, state, item)`. `state` is the fold of one append-only log through one function, `core.step`. Verdicts
pin items. Rules generalize. A rule can only leave items out or set an enumerated field. Only a verdict or a re-mine can add.

### Unit of review and pool (Q1)

The expert reviews a **card**: one case with its claims and its left-out candidates. A judgement lands on the finest **item** it speaks about. Three
item kinds: `case` (admitted, control, rejected, and control candidates that were not selected), `claim` (one per episode and claim id, with the
cases that hold it), `draft` (a dropped candidate, no label text). "Keep example" writes one verdict for the case and one for each claim on it.

`pool.build_pool` reads `spec.lock.yaml`, `episodes.json` and `ledger.jsonl`, loads each episode from the cache and calls `mining.drafts`,
`build_case`, `control_state`, `source.pin` and `gates.check_static`. Each item gets `mined` (in or out), `mined_why` (the miner's words),
`can_include`, display text and **facets**. A facet is a string attribute with at most 12 values, or whose 11 most common values cover half the items
(the rest become `other`). Facets come from generic places only: the claim's own string fields, the opener of the first cited draft (actor kind, actor
id, is owner, event kind, string attrs), the thread (reply count, a person replied), the unit (extension, top directory), the drop reason when it
repeats, and the case (status, claim count, terminal). A claim facet is **editable** when `cases.py` types the field as plain `str`: `severity`,
`category` and `value` are, `backing` and `kind` are not. The workbench holds no list of field names. The pool is cached as
`workbench/pool.<fingerprint>.json` (sha256 of the three run files): about 900 items, or 1,100 for the verdict run.

### Feedback model (Q2)

One type, `Verdict(item, decision, edits, reasons, text, revises)`. `decision` is `in` (accept: suitable for the eval) or `out` (reject). Amend is
`in` with `edits` on editable facets. "Wrongly left out" is `in` on an item the miner left out. Reason options are not a fixed list: each chip is a
`Term` (facet and value) that is true of that item, so a picked reason names the direction to generalize in. Free text is stored word for word.
Feedback about no item ("we need more controls") is a `Request` note. The server stamps reviewer, time, dataset version and lane on the log entry.

### From one judgement to a dataset change, without a model (Q3)

`core.suggest(pool, state, seeds, hints)` runs after every verdict that changes an outcome.

1. Seed terms `T`: one term per facet of the item, plus `mentions=<word>` for each word of the typed text that also occurs in the item's own text.
   Hints: the chips picked, plus terms whose label or value shares a word with the typed text (and a fixed lexicon for the three actor kinds).
2. Candidates: every conjunction of 1 to 3 terms of `T` (at most 175 with 10 facets), with the verdict's effect.
3. Score each over all items of that kind: `flips` (unjudged items whose outcome would change), `confirms` (judged items that agree), `exceptions`
   (judged items that disagree), `clash` (another rule sets the same field to another value).
4. Drop a candidate with no flips, with a clash, or with `exceptions > confirms // 4`. Among candidates with the same flip set keep the one with
   the fewest terms. So each rung is a different blast radius in its shortest wording.
5. Rank by: holds every hint, number of hint terms, fewer exceptions, more confirms, fewer flips. Keep four. Show them smallest first.
6. Each rung is a `Proposal`: a sentence built from facet labels, the exact `Change` to commit, the counts, the old verdicts it meets, five samples.

The verdict is already saved, so walking away loses nothing. An applied rule is a hypothesis: its flipped items go to the `audit` lane, and each later
verdict on them is a confirm or an exception. The same function with `seeds` = all special cases gives the tidy-up proposals. A model plugs in through
`llm.Ask` at two points and can write a decision at neither. (a) `Ask("workbench.rank", ...)` gets the typed sentence and the code-built rungs and
returns rung ids; `check` refuses an id that is not in the list, so it only reorders. (b) `Ask("workbench.tag", ...)` fills a new facet column for a
yes or no question the expert names; `check` refuses a value outside the facet, and ordinary rules then use it. With the `batch` backend the answers
arrive later as proposals.

### Persistence and versions (Q4)

`<run>/workbench/log.jsonl` is the single source of truth: one `Entry` per line (`seq`, `at`, `reviewer`, `on_version`, `lane`, `change`, `prev` =
sha256 of the line before). `State` is never written and never read. Boot folds `core.step` over the lines. Commit order is `step`, append, `fsync`,
answer. A torn last line was never answered, so boot moves it to `log.torn` and says so. A line that `step` refuses stops the boot and names the seq.
`Change.base` must equal the current `seq`, and a repeated `Change.id` returns the first receipt, so a double click or a retry is safe. A dataset
version is a number and a digest. The number counts the entries that changed the digest of the in-set items and their edits. Version N is immutable:
the first lines of the log replayed over the pool snapshot of that time. Version 0 is the mined set.

### No forgetting (Q5)

**Invariant F.** For every state `S` that `step` returns and every item `i` that has a verdict and exists in the pool, `decide(pool, S, i)` has the
decision and edits of the latest verdict on `i`, and that verdict replaced an earlier one only if its `revises` names the earlier entry. For every
item, `decide` differs between `S` and the state before it only if the item is in `preview(change).flips`.

**Enforced by `core.step`.** `genesis` makes the empty state and every other `State` comes from `step`. The log holds changes and not states, and boot
is a fold of `step`. So no code path can build, load or save a state that `step` did not check. Inside: `decide` reads the verdict first, so no rule
can touch a judged item. Rules cannot add, so two rules never fight over membership. `step` refuses a rule that sets a field another rule sets
differently on any item, and a second verdict on an item without `revises`. `preview` is `step` without the append and compares `decide` over every
item, so the diff is complete. A rebase keeps every verdict whose item is gone as an **orphan**, listed and never deleted. Test: a property test over
random change sequences on synthetic pools asserts F after each accepted step.

What the expert sees: a new rule that disagrees with old verdicts lists them under "Kept as you judged", each with version, date and words. If they
are more than one per four confirms, the rule is refused with narrower rungs and "change these N old judgements too" (one `Change`: the rule and N
revising verdicts). A new verdict on a judged item shows the old one and asks for a confirm, which sets `revises`. A verdict against a rule is saved
at once and opens the contest dialog.

### No bloat (Q6)

**Invariant B.** Every state that `step` returns has at most `MAX_RULES = 12` rules. Each rule is a conjunction of at most `MAX_TERMS = 3` facet
terms, cannot name an item, and flipped at least one unjudged item when it was added. No rule is implied by another rule with the same effect.
Every rule has `exceptions(r) <= confirms(r) // 4`, or the state is **contested**. A contested state accepts only verdicts and changes that end the
contest, and it refuses export.

**Enforced by `core.step`.** The types give the term limit. `step` refuses the 13th rule and offers merges as `ways_out` (two rules that differ in one
term's values become one rule). It drops an implied rule, which changes no outcome in any pool. It marks the contest and then refuses everything but
verdicts and fixes (narrow, retire, revise). So after 200 pieces of feedback the Policy screen is at most 12 one-line sentences, each with its
evidence. A **special case** is a verdict that changes an outcome: an exception when a rule matches the item (bounded by the one-in-four ratio), a
one-off when no rule does. One-offs are grouped by reason, and `suggest` offers a rule when three share a description with no exception. Test: 200
random changes, then assert rule count, term count, no implied pair, no contested export.

### Which five next, and when to stop (Q7)

`core.next_batch` is a pure function of pool and state. No batch is stored. Lanes, in order: `audit` (up to 2): unjudged items flipped by the rule
with the fewest confirms, and items that are new after a rebase. `leftout` (1): an unjudged left-out item, round robin over `mined_why` groups,
largest first. `cover` (up to 1, only while some facet value of an in-set item has no verdict): the case that covers the most such values. `spot`
(the rest, at least 1): unjudged in-set cases in order of `sha256(fingerprint + key)`, a uniform sample that repeats after a restart. One card per family.

The number is **trust** `= (J + p * U) / N`. `N` is the cases in the set. `J` is the cases in the set whose every part has a verdict. `U = N - J`.
`p` is the one-sided 90% Wilson lower bound of the share of `spot` cards the expert kept unchanged, counting only spot cards judged after the rule
set last changed. It reads "at least this share of the set is as you would have it". With no sample it is plain coverage, and at full coverage it
is 1. Ready means trust at or over 0.90 and not contested. Beside it: the miss rate (share of `leftout` cards judged in) and the waiting count.

### Feedback that needs a re-mine (Q8)

An `in` verdict on an item with `can_include = false` (a dropped draft, or a case a gate rejected) has outcome `in, waiting`. It is not exported, it
is counted, and it is not stored twice: `core.handoff` derives the **rulings** from the waiting verdicts. A control candidate that passes the static
gates has `can_include = true` and ships at once. Mining complaints are `Request`s in the same log: `actor` (mechanical: `spec.actors[id] = kind`) or
`note` (the expert's words with the card's facet terms). A filter complaint such as "stop taking bot comments nobody acted on" is not a request. It is
an ordinary rule over `raised by kind` and `a person replied`. `Workbench.commit` rewrites `workbench/handoff/spec.next.yaml` (the locked spec plus
actor patches) and `HANDOFF.md` (rulings and notes with the miner's reasons). The owner re-runs the miner. The workbench then opens on a Rebase
screen: the preview of `Change(rebase=<new fingerprint>)` with flips, orphans and rulings now met. Rules apply to the new items at once, which is how
intake feedback improves future examples.

### Export (Q10)

`core.admitted(pool, state)`: for each case item with outcome `in` and not waiting, `Admitted(case=item.case, claims=...)` with its in claims in
ledger order, edits applied by `model_copy(update=edits)` and validated again. A non-control case whose claims are all out has outcome `out,
by="empty"`, so the `Admitted` validator cannot fail and a case never turns into a control. Edits touch enumerated fields only, so the leak and size
gates still hold. An export is a `Change(export=True)`: `step` checks it, then the session writes `exports/v<N>/` through
`make_exporter(spec.export).write(admitted, scratch, run_info)` and renames it, as `run._write_out` does. `run_info` adds `workbench_version` and `digest`.

### Screens (Q9) and module map (Q11)

- **Review**: version, trust bar, five cards, "Next 5". The ladder and the contest dialog open in place. **Rebase** shows at open when the run changed.
- **Dataset**: every item at any version. Filter by in, out, waiting, who decided (you, a rule, the miner) and facet. Two versions give a diff.
- **Policy**: the rules as sentences with confirms, exceptions and reach; narrow, retire, tidy-up; one-offs by reason; waiting items; Export.

```
src/evalminer/workbench/
  model.py     contract, written first and then frozen: every type below. Wire JSON is model_dump of these.
  core.py      (a) pure: genesis, decide, step, preview, suggest, next_batch, health, policy, admitted, handoff
  pool.py      (a) build_pool. The only importer of sources, mining and gates.
  session.py   (b) open_workbench, Workbench. The only module that writes disk. Stamps entries. Owns the Oracle.
  server.py    (b) http.server on 127.0.0.1, checks Host and JSON content type. JSON to model types, no logic.
  static/      (c) index.html, app.js, app.css
cli.py         (b) evalminer workbench RUN_DIR [--port] [--reviewer] [--cache] [--adopt RUN] [--demo]
```

The three builders meet at `model.py` plus the API table. `--demo` serves a pool built from the synthetic episodes in `tests/core/helpers.py`, so (c)
starts on day one and never sees private text. A test asserts that `server.py` imports only `session` and `model`, and that only `core.py` constructs
`State`. Interface depth: the server sees eight methods and one write. Behind them: pool rebuild, facets, both invariants, candidate search, batch
choice, the metric, the log, export, hand-off.

### Type sketch

```python
# model.py
ItemKind = Literal["case", "claim", "draft"]
Decision = Literal["in", "out"]              # in = accept: suitable for the eval. out = reject.
Lane = Literal["spot", "audit", "cover", "leftout", "direct"]
ItemKey = NewType("ItemKey", str)            # "case:<case_id>" | "claim:<episode>/<claim_id>" | "draft:<episode>/<draft_id>"
MAX_RULES, MAX_TERMS, MAX_FACET_VALUES = 12, 3, 12
class Term(Frozen):
    """Matches when item.facets[facet] is in values. Facet "mentions" matches a word in item.words."""
    facet: str; values: tuple[str, ...] = Field(min_length=1)
class Item(Frozen):
    """One thing the expert can judge. Built only by pool.build_pool."""
    key: ItemKey; kind: ItemKind; episode_id: str; mined: Decision; mined_why: str
    card: ItemKey; holders: tuple[ItemKey, ...] = ()   # the case it is shown on; claim -> the cases whose answer holds it
    can_include: bool                        # "in" can ship now: label text and a gated Case exist
    facets: dict[str, str]; words: frozenset[str]; claim: Claim | None = None; case: Case | None = None
    view: dict[str, JsonValue]               # display only, never matched on: heading, texts, links, thread, input
class Facet(Frozen):
    name: str; label: str; values: tuple[str, ...]; editable: bool
class Pool(Frozen):
    fingerprint: str; spec: WorkflowSpec; items: dict[ItemKey, Item]; facets: dict[ItemKind, tuple[Facet, ...]]
class Verdict(Frozen):
    """The expert's judgement of one item. Never deleted. Replaced only by a verdict whose `revises` names it."""
    item: ItemKey; decision: Decision; reasons: tuple[Term, ...] = (); text: str = ""
    edits: dict[str, str] = {}               # editable facet -> value, only with decision "in"
    revises: int | None = None               # seq of the entry that holds the verdict this one replaces
class Rule(Frozen):
    """A generalization. It can leave items out or set an editable field. It cannot add and cannot name an item."""
    id: str; kind: ItemKind                  # id = "r-" + hash of kind, when, effect, edits: adding it twice is one rule
    when: tuple[Term, ...] = Field(min_length=1, max_length=MAX_TERMS)   # conjunction, one term per facet, sorted
    effect: Literal["out", "edit"]; edits: dict[str, str] = {}
    because: str                             # the expert's words, shown on the Policy screen
class Request(Frozen):
    """Feedback only a re-mine can apply. Rulings are not stored: handoff derives them from waiting verdicts."""
    id: str; kind: Literal["actor", "note"]; actor: str | None = None; actor_kind: ActorKind | None = None
    text: str = ""; about: ItemKey | None = None
class Change(Frozen):
    """The only write. One log line. Applied whole or refused whole."""
    id: str; base: int                       # a repeated id returns the first receipt; base != State.seq is stale
    verdicts: tuple[Verdict, ...] = (); add_rules: tuple[Rule, ...] = (); retire_rules: tuple[str, ...] = ()
    requests: tuple[Request, ...] = (); rebase: str | None = None; export: bool = False
class Entry(Frozen):
    """One line of log.jsonl. A review is (item, on_version, reviewer). `prev` is the sha256 of the line before."""
    seq: int; at: datetime; reviewer: str; on_version: int; lane: Lane; change: Change; prev: str
class Outcome(Frozen):
    decision: Decision; edits: dict[str, str] = {}; by: str   # by: "verdict" | "rule:<id>" | "mined" | "empty"
    waiting: bool = False                    # "in", but it cannot ship until the miner labels or gates it
class Refused(Exception):
    """reason: stale | unknown_item | revision | clash | no_effect | budget | born_contested | contested."""
    reason: str; items: tuple[ItemKey, ...]; ways_out: tuple["Proposal", ...]   # always says what to do instead
# core.py: pure. No I/O, no clock, no randomness. Read models (Proposal, Diff, Card, Batch, Health, Policy, Receipt, Handoff) are under HTTP API.
@dataclass(frozen=True)
class State:
    """Built only by genesis and step. Never serialized."""
    seq: int; version: int; digest: str; fingerprint: str
    verdicts: Mapping[ItemKey, tuple[Verdict, Entry]]   # latest per item, orphans included
    rules: tuple[Rule, ...]; requests: tuple[Request, ...]; contested: tuple[str, ...]
Pools = Callable[[str], Pool]                # fingerprint -> pool, for rebase and old versions
def genesis(pool: Pool) -> State: raise NotImplementedError   # version 0: the mined set, no verdicts, no rules
def decide(pool: Pool, state: State, key: ItemKey) -> Outcome:
    """Verdict, else the matching rules (they agree, by F), else mined. The only place precedence lives."""; raise NotImplementedError
def step(pools: Pools, state: State, entry: Entry) -> State:
    """The only function that returns a new State. Raises Refused. Enforces invariants F and B."""; raise NotImplementedError
def preview(pools: Pools, state: State, change: Change) -> Diff:
    """step without the append. flips holds every item whose Outcome differs. A refusal is in Diff.refused."""; raise NotImplementedError
def suggest(pool: Pool, state: State, seeds: Sequence[ItemKey], hints: Sequence[Term] = ()) -> list[Proposal]:
    """Rungs by blast radius. Each would pass step. One seed: a new verdict. Many: tidy-up of special cases."""; raise NotImplementedError
def next_batch(pool: Pool, state: State, k: int = 5) -> Batch:
    """Pure in (pool, state): the same cards after a restart. A contested state returns the contest first."""; raise NotImplementedError
def health(pool: Pool, state: State) -> Health: raise NotImplementedError   # trust = (J + p * U) / N; ready needs no contest
def policy(pool: Pool, state: State) -> Policy: raise NotImplementedError   # rules with evidence, special cases, tidy-ups
def admitted(pool: Pool, state: State) -> list[Admitted]:
    """In and not waiting. A non-control case with no in claim is out, so Admitted's validator holds."""; raise NotImplementedError
def handoff(pool: Pool, state: State) -> Handoff: raise NotImplementedError   # rulings derived from waiting verdicts
# pool.py
def build_pool(run_dir: Path, cache_dir: Path) -> Pool:
    """Ledger plus episode cache -> items and facets. Saves and reuses workbench/pool.<fingerprint>.json."""; raise NotImplementedError
# session.py: the server imports only this and model.
def open_workbench(run_dir: Path, reviewer: str, cache_dir: Path | None = None) -> Workbench:
    """Take the lock, build or load the pool, fold core.step over log.jsonl. Raises on a refused line."""; raise NotImplementedError
class Workbench:
    seq: int
    def batch(self, k: int = 5) -> Batch: raise NotImplementedError
    def preview(self, change: Change) -> Diff: raise NotImplementedError
    def commit(self, change: Change) -> Receipt:
        """Stamp an Entry, step, append, fsync, then write export or hand-off files. Raises Refused."""; raise NotImplementedError
    # Read-only: card(key) -> Card; browse(kind, where, version, offset) -> Page; policy() -> Policy; history() -> list[Entry]; diff(a, b) -> Diff
```

### HTTP API

| Method and path | Request body | Response |
|---|---|---|
| GET `/api/state` | | `{run, reviewer, seq, version, health: Health, facets: {kind: [Facet]}, rebase: Diff or null}` |
| GET `/api/batch?k=5`, `/api/card/{key}` | | `Batch`, `Card` |
| GET `/api/items?kind=&decision=&by=&f.<facet>=&version=&offset=` | | `Page` |
| POST `/api/preview` | `Change` | `Diff` |
| POST `/api/commit` | `Change` (verdicts, rules, requests, rebase or export) | 200 `Receipt`, 409 `Refused` |
| GET `/api/policy` | | `Policy` (holds the `Handoff`) |
| GET `/api/versions`, `/api/diff?from=&to=` | | `[{version, seq, at, reviewer, summary, cases_in}]`, `Diff` |

```jsonc
Batch    {"seq": 41, "version": 7, "cards": [Card], "health": Health}
Card     {"key": "case:acme--infra--101--aaa111", "lane": "spot", "why": "random check", "title": "acme/infra 101", "url": "...",
          "input": "Review the exact infrastructure change in ...", "parts": [Part]}   // the case, then claims, then left-out drafts
Part     {"key": "claim:acme--infra--101/f-7ed254061a01", "kind": "claim", "outcome": Outcome, "mined": {"decision": "in", "why": ""},
          "verdict": {"verdict": Verdict, "seq": 12, "on_version": 3, "reviewer": "dana", "at": "..."} or null,
          "view": {"heading": "...", "texts": {"statement": "..."}, "links": ["..."], "thread": [{"actor": "octo", "actor_kind": "person", "at": "...", "body": "..."}]},
          "fields": {"severity": "high"}, "editable": {"severity": ["critical", "high", "medium", "low"]},
          "chips": [{"term": {"facet": "category", "values": ["security_safety"]}, "say": "category is security_safety"}]}
Receipt  {"seq": 42, "version": 8, "diff": Diff, "suggestions": [Proposal], "contests": [Contest], "health": Health,
          "export": {"dir": ".../exports/v8", "files": {"cases.jsonl": "..."}} or null}
Proposal {"id": "p-9f1c", "say": "Leave out every finding where category is design_slop", "change": Change,
          "flips": 11, "cases_emptied": 2, "confirms": 3, "exceptions": [Row], "sample": [Row]}
Diff     {"base": 41, "flips": [{"key": "...", "from": Outcome, "to": Outcome}], "cases_in": [79, 77], "claims_in": [125, 114],
          "exceptions": [{"row": Row, "rule": "r-1a2b3c"}], "orphans": [Row], "dropped_rules": ["r-..."], "refused": Refused or null}
Refused  {"reason": "born_contested", "say": "This rule disagrees with 2 of your 3 earlier judgements.", "items": ["..."], "ways_out": [Proposal]}
Health   {"trust": 0.87, "target": 0.9, "ready": false, "cases_in": 77, "judged": 41, "spot": {"n": 18, "kept": 17},
          "missed": {"n": 6, "in": 1}, "rules": 4, "rule_budget": 12, "special_cases": 5, "contested": 0, "waiting": 2, "requests": 1}
Policy   {"rules": [{"rule": Rule, "say": "...", "decides": 11, "confirms": 4, "exceptions": [Row], "contested": false}],
          "one_offs": [{"reason": "style, not a defect", "rows": [Row]}], "tidy": [Proposal], "handoff": Handoff}
Row      {"key": "...", "kind": "claim", "heading": "...", "outcome": Outcome, "facets": {"category": "design_slop"}}    // Page {"total": 125, "rows": [Row]}
Outcome  {"decision": "out", "edits": {}, "by": "rule:r-1a2b3c", "waiting": false}                  // Contest = Refused plus {"rule": Rule, "confirms": 2}
Handoff  {"spec_next": ".../spec.next.yaml", "rulings": [{"item": "draft:acme--infra--101/t-901", "mined_why": "...", "text": "..."}], "actors": {"reviewbot": "system"}, "notes": ["..."]}
```

## Synthesis decision

## Tradeoffs accepted

- We accept that rules cannot add items, so every "wrongly left out" pattern needs a re-mine, in exchange for rules that never put unreviewed
  content in the set and never depend on order.
- We accept rules of at most three enumerated terms (no numbers, no negation), in exchange for one-sentence rules and a candidate space that code
  can search in full without a model.
- We accept a hard budget of 12 rules and a one-in-four exception ratio that can force a merge, in exchange for a size bound that needs no discipline.
- We accept that "Keep example" pins every claim on the card, so a later rule meets more old verdicts, in exchange for no forgetting by construction.
- We accept amend on enumerated fields only (text rewrites go to the hand-off), in exchange for not running the leak and format checks again.
- We accept that trust drops when the rule set changes, in exchange for never counting a sample a rule was fitted on.
- We accept a full replay at boot, a full `decide` pass per commit with no index, and a pool snapshot that copies private text inside the run
  dir, in exchange for one source of truth and old versions that survive a re-run. At 1,100 items and 12 rules a pass takes milliseconds.

## Alternatives considered

- **Verdict-only overlay.** Each judgement edits one item and bulk edit is a table selection. It hides almost nothing: the expert does every item
  by hand (501 in the verdict run), nothing carries to the next run, and the result is the pile of special cases by definition.
- **Ordered rule list, last match wins.** Every judgement appends a rule and later rules override earlier ones. The interface is small, but
  forgetting is its default behaviour, blast radius depends on order, and a separate regression check has to be added beside it.
- **Feedback edits the spec, then re-mine.** One lineage, no overlay. It needs a model for every change, cannot pin one item, and nobody can
  preview the blast radius of a prompt edit.
- **Fit a classifier on the verdicts.** No rungs to pick, but it is unreadable, a refit can flip old decisions, and nobody can confirm what changed.

## Implementation reconciliation

## Open questions and risks

- A ruling needs a small miner change: an input that puts the expert's ruling in that episode's label ask and refuses a reply that drops the
  draft. Is "the expert ruled it in" an admissible `backing`, next to `person` and `corrected`?
- Are 12 rules and one exception per four confirms the right numbers? Is an unauthenticated `--reviewer` name enough for the review record?
- Can `source.pin` and `check_static` run offline for about 390 unselected control candidates in seconds, or should a candidate be gated on first keep?
- Should "Keep example" pin every claim on the card, or only the case and the claims the expert opened?
- Is trust on spot cards since the last rule change too strict for a 79-case set, where full review is 16 batches?
- The existing eval UI contract says not to start a second viewer. Is this a separate app, or should (c) be a mode of that viewer?

## Next implementation step

Land `model.py`, the `core.py` stubs and a synthetic `demo_pool()`, then write the property tests for F and B against `step` before other bodies.
