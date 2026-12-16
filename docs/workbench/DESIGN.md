# Eval workbench: design (synthesized)

This is the binding design. It is the "fable" candidate with grafts from the "astra" candidate.
**Where the text below the amendments disagrees with `src/evalminer/workbench/model.py` or with an
amendment, `model.py` and the amendment win.** The candidate as written is kept in `design-fable.md`.

## Synthesis decision

Base: the fable candidate. Judgements pin items, a bounded rule set generalizes, the dataset is the pure
function `decide(pool, state, item)`, the log of changes is the only thing on disk, and `core.step` is the
only function that returns a state.

Why it is the base. The product must make future mined examples better, not only fix this set. A small,
readable rule list carries to the next run. The astra candidate stores only per-case decisions, which makes
bloat impossible but also makes the set an opaque list and carries nothing forward. The fable candidate also
saves a judgement before it asks about generalizing, which keeps review fast.

Grafted from the astra candidate:

- The import never touches the network. A source that could fetch is built with a fetch that refuses.
  What cannot be rebuilt offline is reported in `Pool.problems`, never replaced by an empty value.
- Dropped drafts repeat across ledger rows of one episode. They are deduplicated by (episode, draft id).
  Thread text comes from `mining.evidence_threads`, which also covers drafts raised on an unknown state.
- A preview is computed by the same function as a commit, and it reports cases that become empty and
  earlier judgements that disagree in their own sections, never netted out of the totals.
- Only the expert's own judgements count as confirms. Items a rule moved never count as support.
- Serving rules: bind 127.0.0.1 only, check the Host header, require JSON on POST, send
  `Cache-Control: no-store`. The page renders mined text with `textContent` and links only http(s) URLs.
- The request handler is a plain function `handle(method, path, query, body) -> (status, headers, bytes)`
  that the socket server wraps, so the API is testable with no socket.

Rejected from the astra candidate: SQLite (a JSONL log is inspectable and enough for one writer), whole-case
ballots as the protected unit (per-item judgements are finer and "Keep example" still pins the whole card),
and the fixed hypergeometric check sample (one trust number that reaches 1 at full coverage fits sets of
under 100 cases better).

## Amendments (binding)

1. **Names.** The expert's call is `Judgement` (not `Verdict`, which is already a claim kind in
   `cases.py`). `Change.judgements` holds them. `Flip` has `before` and `after`. `Health.spot` and
   `Health.missed` are `Sample(n, yes)`. `Part.judged` holds the current judgement. All names are in `model.py`.
2. **CLI.** `evalminer serve --run-dir RUN [--port 8765] [--reviewer NAME] [--cache DIR]`. Reviewer defaults
   to `$USER`. No `--adopt` and no `--demo` in this build.
3. **Pool population.** Items are: a `case` for every ledger row that has a `case_id` (status admitted,
   control or rejected); a `claim` for every distinct (episode, claim id) on those rows, with `holders` = the
   case items that list it; a `draft` for every distinct (episode, draft id) in any row's `dropped`. Skipped
   episodes with no draft and control candidates that were not selected are **not** items. They are counted
   in `Pool.funnel`.
4. **mined and can_include.** A case on an admitted or control row is mined `in`. A case on a rejected row is
   mined `out`, `mined_why` is the row's reason, `can_include` is False. A claim is mined `in` when at least
   one holder is mined `in`. A draft is mined `out` with the miner's reason and `can_include` False. A draft
   whose id is cited by a claim on the same episode is not an item (it became that claim).
5. **Cards.** A draft's `card` is the first case item of its episode that is mined `in`, else the first case
   item of its episode, else itself. A claim's `card` is its first holder.
6. **Rebuilding cases.** `Case` objects come from `mining.build_case(episode, state, row.pin, spec,
   is_control=row.status == "control")`. The pin is read from the ledger row. `source.pin` and
   `gates.check_static` are not called.
7. **Facets** (derived, no field-name lists). For a claim: every field typed plain `str` on the claim model
   that has at most `MAX_FACET_VALUES` distinct values in the pool (these are `editable`); for every optional
   field, `<field> set` yes or no; `cites` as `1` or `2+`. From the opener of the first cited draft:
   `raised by` (actor kind), `raiser` (actor id), `raised by owner` yes or no. From the thread: `replies`
   (`0`, `1`, `2+`), `a person replied` yes or no, `owner replied` yes or no. From the unit: `file type`
   (extension) and `top directory`. From the case: `claims on case` (`1`, `2`, `3+`), `episode ended`
   (terminal), `round` (`first` or `later` by state ordinal). For a draft: the opener, thread and unit facets,
   plus `miner reason` (the reason string when at least 3 drafts share it, else `other`). For a case:
   `status`, `claims on case`, `episode ended`. A facet keeps its `MAX_FACET_VALUES - 1` most common values
   and maps the rest to `other`. A facet with one value in the whole pool is dropped.
8. **Lanes are recomputed, not remembered.** At commit, the session calls `core.next_batch` on the state
   before the change. A judgement on an item of a card in that batch gets that card's lane. Any other gets
   `direct`.
9. **Rebase is phase 2.** The types are in the contract. Build it only after everything else passes its
   tests. Until then, opening a run whose fingerprint differs from the log's fails with a clear message.
10. **Model slots are designed, not built.** `StateView.model` is None. The Policy screen says so in one line.
11. **Paths.** Everything the workbench writes is under `<run>/workbench/`: `log.jsonl`, `.lock`,
    `pool.<fingerprint>.json`, `exports/v<N>/`, `handoff/`. Nothing else in the run dir is touched.
12. **Read endpoints added.** `GET /api/state` returns `StateView`. `GET /api/versions` returns
    `list[VersionInfo]`. `GET /api/items` takes `kind`, `decision`, `by` (`judgement`, `rule`, `mined`,
    `empty`), `waiting`, `q` (substring of the heading or text), repeated `f.<facet>=<value>`, `offset`,
    `limit` and returns `Page`. `POST /api/commit` answers 200 with `Receipt` or 409 with `Refusal`.
    `POST /api/preview` always answers 200 with `Diff` (a refusal is in `Diff.refused`).
13. **`decide`, exactly.** In this order. (a) A judgement on the item: its decision and edits, `by="judgement"`,
    `waiting` is True when the decision is `in` and `can_include` is False. (b) Otherwise, an item mined `out`
    stays `out`, `by="mined"` (rules cannot add). (c) Otherwise the active rules of the item's kind that match:
    any `out` rule gives `out`, `by="rule:<id>"` (lowest id when several match); otherwise the edits of every
    matching `edit` rule are merged, `by="rule:<id>"`. (d) Otherwise `in`, `by="mined"`. Then one derived
    override: a case that is not a control and has no claim with outcome `in` is `out`, `by="empty"`, even when
    it is judged `in`. This override is the only exception to invariant F. It shows in the diff, and the kept
    example counts as an exception to each claim rule that took one of its claims (see "A kept example" below).
14. **What ships.** A claim ships on a holder when the claim's outcome is `in` and not waiting and the holder's
    outcome is `in`. `Health.claims_in` and `Diff.claims_in` count claims that ship on at least one case.
15. **"Keep example"** is one `Change` with a judgement `in` for the case and for each claim on the card whose
    outcome is `in`. Parts that are out are not touched.
16. **Trust, exactly.** `N` = cases with outcome `in`. `J` = those whose case item and every claim item it
    holds have a judgement. Drafts on the card do not count. `U = N - J`. A *spot card* is a card whose case
    and claims were all judged in entries with lane `spot` after `rules_changed_at`. It is *kept* when every
    one of those judgements is `in` with no edits. `p` is the one-sided 90% Wilson lower bound of kept over
    spot cards, and 0 when there are none. `trust = (J + p * U) / N`, and 1.0 when `N` is 0. `missed` counts
    draft judgements with lane `leftout`; `yes` are the ones judged `in`.
17. **Proposal changes are replayable.** A `Proposal.change` carries a fresh id and the base seq of the state
    it was computed on. The page sets `base` to the seq it last saw before committing it. `step` validates
    the change against the current state, so a proposal that no longer has an effect is refused as `no_effect`.
18. **Sentences.** `say` strings use the facet labels and the noun of the item kind: the claim's `kind` value
    for claims (for example "finding" or "verdict"), "left-out candidate" for drafts, "example" for cases.
    Example: "Leave out every finding where raised by is agent and a person replied is no".
19. **Static files.** `GET /` serves `static/index.html`. `GET /static/<name>` serves a file from the package's
    `static/` directory, by bare name only. The UI owns those files. The server reads them on each request so
    a UI edit needs no restart.

---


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

The dataset is a pure function, `decide(pool, state, item)`. `pool` is everything the miner saw. `state` is the fold of one append-only log through
one function, `core.step`. Verdicts pin items. Rules generalize. A rule can only leave items out or set an enumerated field. Only a verdict or a
re-mine can add.

### Unit of review and pool (Q1)

The expert reviews a **card**: one case with its claims and its left-out candidates. A judgement lands on the finest **item** it speaks about. Three
item kinds: `case` (admitted, control, rejected, and control candidates that were not selected), `claim` (one per episode and claim id, with the
cases that hold it), `draft` (a dropped candidate, no label text). "Keep example" writes one verdict for the case and one for each claim on it.

`pool.build_pool` reads `spec.lock.yaml`, `episodes.json` and `ledger.jsonl`, loads each episode from the cache and calls `mining.drafts`,
`build_case`, `control_state`, `source.pin` and `gates.check_static`. Each item gets `mined` (in or out), `mined_why` (the miner's words),
`can_include`, display text and **facets**. A facet is a string attribute with at most 12 values, or whose 11 most common values cover half the
items (the rest become `other`). Facets come from generic places only: the claim's own string fields, whether an optional field is set, the opener
of the first cited draft (actor kind, actor id, is owner, event kind, string attrs), the thread (reply count, a person replied), the unit
(extension, top directory), the drop reason when it repeats, and the case (status, claim count, episode terminal, string attrs). A claim facet is
**editable** when `cases.py` types the field as plain `str`: `severity`, `category` and `value` are, `backing` and `kind` are not. The workbench
holds no list of field names. The pool is cached as `workbench/pool.<fingerprint>.json`; the fingerprint is the sha256 of the three run files.
Findings run: about 900 items. Verdict run: about 1,100.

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
6. Each rung is a `Proposal`: a sentence built from facet labels, the exact `Change` to commit, the counts, the examples that become empty, the
   exceptions with their old verdicts, and five samples in hash order.

The verdict is already saved, so walking away loses nothing. An applied rule is a hypothesis: its flipped items go to the `audit` lane, and each
later verdict on them is a confirm or an exception. The same function with `seeds` = all special cases gives the tidy-up proposals on the Policy
screen. A tidy-up proposal is offered only when it makes no exception at all: no judgement disagrees with it, and it empties no
example the expert kept. A model plugs in through `llm.Ask` at two points and can write a decision at neither. (a) `Ask("workbench.rank", ...)` gets the typed
sentence and the code-built rungs and returns rung ids. `check` refuses an id that is not in the list. It only reorders. (b)
`Ask("workbench.tag", ...)` fills a new facet column for a yes or no question the expert names. `check` refuses a value outside the facet, and
ordinary rules then use it. With the `batch` backend the answers arrive later as proposals on the Policy screen. Slot (b) is not built first.

### Persistence and versions (Q4)

`<run>/workbench/log.jsonl` is the single source of truth: one `Entry` per line (`seq`, `at`, `reviewer`, `on_version`, `lane`, `change`, `prev` =
sha256 of the line before). `State` is never written and never read. Boot folds `core.step` over the lines. Commit order is `step`, append, `fsync`,
answer. A torn last line was never answered, so boot moves it to `log.torn` and says so. A line that `step` refuses stops the boot and names the
seq. `Change.base` must equal the current `seq`, and a repeated `Change.id` returns the first receipt, so a double click or a retry is safe. A
`flock` on `.lock` keeps a second process out. A dataset version is a number and a digest. The number counts the entries that changed the digest of
the in-set items and their edits. Version N is immutable: it is the first lines of the log replayed over the pool snapshot of that time, which is
kept even after a re-run rewrites the ledger. Version 0 is the mined set.

### No forgetting (Q5)

**Invariant F.** For every state `S` that `step` returns and every item `i` that has a verdict and exists in the pool, `decide(pool, S, i)` has the
decision and edits of the latest verdict on `i`, and that verdict replaced an earlier one only if its `revises` names the earlier entry. For every
item, `decide` differs between `S` and the state before it only if the item is in `preview(change).flips`.

**Enforced by `core.step`.** It is the only function that returns a `State`, the log holds changes and not states, and boot is a fold of `step`. So
no code path can build, load or save a state that `step` did not check. Inside: `decide` reads the verdict first, so no rule can touch a judged
item. Rules cannot add, so two rules never fight over membership. `step` refuses a rule that sets a field another rule sets differently on any item,
and a second verdict on an item without `revises`. `preview` is `step` without the append and compares `decide` over every item, so the diff is
complete. A rebase keeps every verdict whose item is gone as an **orphan**, listed and never deleted. Test: a property test over random change
sequences on synthetic pools asserts F after each accepted step.

What the expert sees: a new rule that disagrees with old verdicts lists them under "Kept as you judged", each with version, date and words. If they
are more than one per four confirms, the rule is refused with narrower rungs and "change these N old judgements too" (one `Change` with the rule and
N revising verdicts). A new verdict on a judged item shows the old one and asks for a confirm, which sets `revises`. A verdict against a rule is
saved at once and opens the contest dialog.

### No bloat (Q6)

**Invariant B.** Every state that `step` returns has at most `MAX_RULES = 12` rules. Each rule is a conjunction of at most `MAX_TERMS = 3` facet
terms, cannot name an item, and flipped at least one unjudged item when it was added. No rule is implied by another rule with the same effect.
Every rule has `exceptions(r) <= confirms(r) // 4`, or the state is **contested**. A contested state accepts only verdicts and changes that end the
contest, and it refuses export.

**Enforced by `core.step`.** The types give the term limit. `step` refuses the 13th rule and offers merges as `ways_out` (two rules that differ in
one term's values become one rule). It drops an implied rule, which changes no outcome in any pool. It marks the contest and then refuses everything
but verdicts and fixes (narrow, retire, revise). So after 200 pieces of feedback the Policy screen is at most 12 one-line sentences, each with its
evidence. A **special case** is a verdict that changes an outcome. It is an exception when it disagrees with a rule that matches the item (bounded by
the one-in-four ratio) and a one-off when no rule lists it as an exception. A kept item whose corrected fields no longer match a rule is no
exception to that rule: the expert said the field the rule reads was wrong. A field the rule itself sets does not count. A correction only
takes an exception away. A kept item that carries the values a rule sets confirms that rule whatever else was corrected, so a stored log
replays the same way. `core._agrees` is
the one place a verdict is read against a rule (added for the studio, see `studio/DESIGN.md`, "Implementation reconciliation"). One-offs are grouped by reason, and `suggest` offers a rule when three or more share a description with no
exception. `Health` reports rules plus special cases. Test: 200 random changes, then assert the rule count, the term count, no implied pair, and
that every accepted export has no contested rule.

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
gates has `can_include = true` and ships at once. Mining complaints are `Request`s in the same log: `actor` (mechanical: `spec.actors[id] = kind`)
or `note` (the expert's words with the facet terms of the card). A filter complaint such as "stop taking bot comments nobody acted on" is not a
request. It is an ordinary rule over `raised by kind` and `a person replied`. `Workbench.commit` rewrites `workbench/handoff/spec.next.yaml` (the
locked spec plus actor patches, version plus 1) and `HANDOFF.md` (rulings and notes with the miner's reasons). The owner re-runs the miner. The
workbench then opens on a Rebase screen: the preview of `Change(rebase=<new fingerprint>)` with flips, orphans and rulings now met. Rules apply to
the new items at once, which is how intake feedback improves future examples (`--adopt OLD_RUN` copies a log onto a new run). Items that came from
a ruling go to the `audit` lane.

### Export (Q10)

`core.admitted(pool, state)`: for each case item with outcome `in` and not waiting, `Admitted(case=item.case, claims=...)` with its in claims in
ledger order, edits applied by `model_copy(update=edits)` and validated again. A non-control case whose claims are all out has outcome `out,
by="empty"`, so the `Admitted` validator cannot fail and a case never turns into a control. Edits touch enumerated fields only, so the leak and size
gates still hold. An export is a `Change(export=True)`: `step` checks it, then the session writes `exports/v<N>/` through
`make_exporter(spec.export).write(admitted, scratch, run_info)` and renames it, as `run._write_out` does. `run_info` adds `workbench_version` and `digest`.

### Screens (Q9) and module map (Q11)

- **Review**: version, trust bar, five cards, "Next 5". The ladder and the contest dialog open in place.
- **Dataset**: every item at any version. Filter by in, out, waiting, who decided (you, a rule, the miner) and facet. Two versions give a diff.
- **Policy**: the rules as sentences with confirms, exceptions and reach; narrow, retire, tidy-up; one-offs by reason; waiting items; Export.
- **Rebase**: shown at open when the run changed.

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

The three builders meet at `model.py` plus the API table. `--demo` serves a pool built from the synthetic episodes in `tests/core/helpers.py`, so
(c) starts on day one and never sees private text. A test asserts that `server.py` imports only `session` and `model`, and that only `core.py`
constructs `State`. Interface depth: the server sees eight methods and one write. Behind them are the pool rebuild, facet derivation, both
invariants, the candidate search, batch choice, the metric, the log, export and hand-off. A caller has no other way to change anything.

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
    key: ItemKey; kind: ItemKind; episode_id: str
    card: ItemKey                            # the case it is shown on; a left-out item with no case is its own card
    holders: tuple[ItemKey, ...] = ()        # claim -> the cases whose answer holds it
    mined: Decision; mined_why: str
    can_include: bool                        # "in" can ship now: label text and a gated Case exist
    facets: dict[str, str]; words: frozenset[str]; claim: Claim | None = None; case: Case | None = None
    view: dict[str, JsonValue]               # display only, never matched on: heading, texts, links, thread, input
class Facet(Frozen):
    name: str; label: str; values: tuple[str, ...]; editable: bool
class Pool(Frozen):
    fingerprint: str; spec: WorkflowSpec; items: dict[ItemKey, Item]; facets: dict[ItemKind, tuple[Facet, ...]]
class Verdict(Frozen):
    """The expert's judgement of one item. Never deleted. Replaced only by a verdict whose `revises` names it."""
    item: ItemKey; decision: Decision
    edits: dict[str, str] = {}               # editable facet -> value, only with decision "in"
    reasons: tuple[Term, ...] = (); text: str = ""
    revises: int | None = None               # seq of the entry that holds the verdict this one replaces
class Rule(Frozen):
    """A generalization. It can leave items out or set an editable field. It cannot add and cannot name an item."""
    id: str                                  # "r-" + hash of kind, when, effect, edits: adding it twice is one rule
    kind: ItemKind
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
    decision: Decision; edits: dict[str, str] = {}
    by: str                                  # "verdict" | "rule:<id>" | "mined" | "empty"
    waiting: bool = False                    # "in", but it cannot ship until the miner labels or gates it
class Refused(Exception):
    """reason: stale | unknown_item | revision | clash | no_effect | budget | born_contested | contested."""
    reason: str; items: tuple[ItemKey, ...]; ways_out: tuple["Proposal", ...]   # always says what to do instead
# Read models (shapes under HTTP API): Proposal, Diff, Card, Batch, Health, Policy, Receipt, Handoff, Page.

# core.py: pure. No I/O, no clock, no randomness.
@dataclass(frozen=True)
class State:
    """Built only by genesis and step. Never serialized."""
    seq: int; version: int; digest: str; fingerprint: str
    verdicts: Mapping[ItemKey, tuple[Verdict, Entry]]   # latest per item, orphans included
    rules: tuple[Rule, ...]; requests: tuple[Request, ...]; contested: tuple[str, ...]
Pools = Callable[[str], Pool]                # fingerprint -> pool, for rebase and old versions
def genesis(pool: Pool) -> State:
    """Version 0: the mined set, no verdicts, no rules."""; raise NotImplementedError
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
def health(pool: Pool, state: State) -> Health:
    """trust = (J + p * U) / N. ready needs trust >= target and no contest."""; raise NotImplementedError
def policy(pool: Pool, state: State) -> Policy:
    """At most MAX_RULES sentences with evidence, the special cases, tidy-ups, waiting items, requests."""; raise NotImplementedError
def admitted(pool: Pool, state: State) -> list[Admitted]:
    """In and not waiting. A non-control case with no in claim is out, so Admitted's validator holds."""; raise NotImplementedError
def handoff(pool: Pool, state: State) -> Handoff:
    """Rulings derived from waiting verdicts, actor patches folded into the locked spec, notes."""; raise NotImplementedError

# pool.py
def build_pool(run_dir: Path, cache_dir: Path) -> Pool:
    """Ledger plus episode cache -> items and facets. Saves and reuses workbench/pool.<fingerprint>.json."""; raise NotImplementedError

# session.py: the server imports only this and model.
def open_workbench(run_dir: Path, reviewer: str, cache_dir: Path | None = None) -> Workbench:
    """Take the lock, build or load the pool, fold core.step over log.jsonl. Raises on a refused line."""; raise NotImplementedError
class Workbench:
    seq: int
    def batch(self, k: int = 5) -> Batch: raise NotImplementedError
    def card(self, key: ItemKey) -> Card: raise NotImplementedError
    def browse(self, kind: ItemKind | None, where: Sequence[Term], version: int | None, offset: int) -> Page: raise NotImplementedError
    def preview(self, change: Change) -> Diff: raise NotImplementedError
    def commit(self, change: Change) -> Receipt:
        """Stamp an Entry, step, append, fsync, then write export or hand-off files. Raises Refused."""; raise NotImplementedError
    def policy(self) -> Policy: raise NotImplementedError
    def history(self) -> list[Entry]: raise NotImplementedError
    def diff(self, from_version: int, to_version: int) -> Diff: raise NotImplementedError
```

### HTTP API

| Method and path | Request body | Response |
|---|---|---|
| GET `/api/state` | | `{run, reviewer, seq, version, health: Health, facets: {kind: [Facet]}, rebase: Diff or null}` |
| GET `/api/batch?k=5`, `/api/card/{key}` | | `Batch`, `Card` |
| GET `/api/items?kind=&decision=&by=&f.<facet>=&version=&offset=` | | `Page` |
| POST `/api/preview` | `Change` | `Diff` |
| POST `/api/commit` | `Change` (verdicts, rules, requests, rebase or export) | 200 `Receipt`, 409 `Refused` |
| GET `/api/policy`, `/api/handoff` | | `Policy`, `Handoff` |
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
Outcome  {"decision": "out", "edits": {}, "by": "rule:r-1a2b3c", "waiting": false}
Receipt  {"seq": 42, "version": 8, "diff": Diff, "suggestions": [Proposal], "contests": [Contest], "health": Health,
          "export": {"dir": ".../exports/v8", "files": {"cases.jsonl": "..."}} or null}
Proposal {"id": "p-9f1c", "say": "Leave out every finding where category is design_slop", "change": Change,
          "flips": 11, "cases_emptied": 2, "kept_emptied": 0, "cases_returned": 0, "confirms": 3, "exceptions": [Row], "sample": [Row]}
Diff     {"base": 41, "flips": [{"key": "...", "from": Outcome, "to": Outcome}], "cases_in": [79, 77], "claims_in": [125, 114],
          "exceptions": [{"row": Row, "rule": "r-1a2b3c"}], "orphans": [Row], "dropped_rules": ["r-..."], "refused": Refused or null}
Refused  {"reason": "born_contested", "say": "This rule disagrees with 2 of your 3 earlier judgements.", "items": ["..."], "ways_out": [Proposal]}
Contest  {"rule": Rule, "say": "...", "confirms": 2, "exceptions": [Row], "ways_out": [Proposal]}       // narrow, retire, revise
Health   {"trust": 0.87, "target": 0.9, "ready": false, "cases_in": 77, "judged": 41, "spot": {"n": 18, "kept": 17},
          "missed": {"n": 6, "in": 1}, "rules": 4, "rule_budget": 12, "special_cases": 5, "contested": 0, "waiting": 2, "requests": 1}
Policy   {"rules": [{"rule": Rule, "say": "...", "decides": 11, "confirms": 4, "exceptions": [Row], "contested": false}],
          "one_offs": [{"reason": "style, not a defect", "rows": [Row]}], "tidy": [Proposal], "waiting": [Row], "requests": [Request]}
Row      {"key": "...", "kind": "claim", "heading": "...", "outcome": Outcome, "facets": {"category": "design_slop"}}    // Page {"total": 125, "rows": [Row]}
Handoff  {"spec_next": ".../handoff/spec.next.yaml", "rulings": [{"item": "draft:acme--infra--101/t-901", "mined_why": "...", "text": "..."}],
          "actors": {"reviewbot": "system"}, "notes": ["..."]}
```

## Tradeoffs accepted

- We accept that rules cannot add items, so every "wrongly left out" pattern needs a re-mine, in exchange for rules that never put unreviewed
  content in the set and never depend on order.
- We accept rules limited to three enumerated terms (no numbers, no negation, no pattern beyond `mentions`), in exchange for one-sentence rules
  and a candidate space small enough to search fully without a model.
- We accept a hard budget of 12 rules and a one-in-four exception ratio that sometimes force a merge or a narrower rule, in exchange for a bound
  on policy size that does not depend on discipline.
- We accept that "Keep example" pins every claim on the card, so a later rule meets more old verdicts, in exchange for no forgetting by construction.
- We accept that amend covers enumerated fields only and that text rewrites go to the hand-off, in exchange for not running the leak and format
  checks again in the workbench.
- We accept that trust drops when the rule set changes, in exchange for never counting a sample a rule was fitted on.
- We accept a full replay at boot and a full `decide` pass per commit with no index, and a pool snapshot that copies private text inside the run
  dir. At 1,100 items and 12 rules a pass is milliseconds, and the snapshot keeps old versions alive after a re-run.

## Alternatives considered

- **Verdict-only overlay.** Each judgement edits one item and bulk edit is a table selection. It hides almost nothing: the expert does every item
  by hand (501 in the verdict run), nothing carries to the next run, and the result is the pile of special cases by definition.
- **Ordered rule list, last match wins.** Every judgement appends a rule and later rules override earlier ones. The interface is small, but
  forgetting is its default behaviour, blast radius depends on order, and a separate regression check has to be added beside it.
- **Feedback edits the spec, then re-mine.** One lineage and no overlay. It needs a model for every change, cannot pin one item, and a prompt edit
  has a blast radius nobody can preview.
- **Fit a classifier on the verdicts.** It generalizes with no rungs to pick. It is unreadable, a refit can flip old decisions, and the expert
  cannot confirm what a refit changed.

## Implementation reconciliation

The build deviates from the text above in these places. Each one is accepted.

- **Five optional model fields.** `Item.claim_keys` (a case's claims in ledger order), `Entry.lanes` (per-item lane when one entry holds
  judgements from several cards), `Entry.fingerprint` (the pool an entry was written against), `Diff.rebase` and `Diff.rulings_met` (the
  rebase preview). All are additive.
- **Version identity.** The version number rises when the dataset digest changes. Retiring a rule that decides items makes a version.
  Retiring a rule that every judgement already overrides does not. The digest covers the exportable cases, their rendered
  inputs, their claims and the edits. A judgement that only confirms the mined outcome, or a waiting "in" on a left-out candidate, appends
  to the log and does not raise the version.
- **Rule ids.** A rule the workbench proposes gets a deterministic id from its content. A rule id the client supplies is kept.
- **Rebase** shipped in this build (amendment 9 put it in phase 2). An item missing from the new pool counts as mined out, and its
  judgement is kept as an orphan. A stored judgement is never rewritten. A correction whose value the new run does not offer stays in
  the log and is left unapplied (`core._fits`), so the item reads with its mined value. The item is queued for review each time a
  correction stops fitting, and the diff lists it (`Diff.edits_dropped`). The list is by field (`core._unapplied`). It holds an item
  when this re-mine stops applying a field that applied before, so a second field lost on a later re-mine is listed too. A comparison
  that crosses no re-mine lists none. A later run that offers the value again applies the correction again.
  An unapplied correction still counts as disagreement with a rule on that field. It is not counted as a spot check kept as it was,
  and it is not a one-off. A rule proposed from judgements uses only the corrections that apply. A change that moves to a new run
  and judges in the same step is read against the new run (`core._judged_on`).
  An active rule that sets a value blocks the rebase only when an item it matches cannot take that value in the new run. Then the
  rebase is refused until the rule is retired. `Diff.rewritten` lists the items in the set that the two runs mined differently or list
  under different examples, so a re-mine that changes mined content does not raise the version with an empty diff. Two gaps remain.
  A re-mine that only reorders the ledger, or only changes the JSON type of an unused value, changes the digest and lists nothing.
  The same instant written with another UTC offset is listed as a difference.
- **`Flip` versus `Proposal.flips`.** `Diff.flips` holds every item whose `Outcome` or place in the exported set differs, including a
  change in who decides it. `Flip.ships` gives that place before and after, so a claim that leaves with its example is listed even though
  its own outcome is unchanged. `Proposal.flips` and `Proposal.sample` count the unjudged items whose decision, edits, waiting state or
  place in the set change. One function (`_shipped`) defines the exported set for the counts, the flips and the proposals. Narrowing a rule
  moves every item it still decides to the new rule id, so the two numbers differ there. The page shows the changes to the set first and
  the changes in who decides second.
- **Suggestion ladder (replaces steps 4 and 5 of the ranking above).** The ladder starts from what the expert said. The chips are that
  statement. With no chips, the words of the note that name a facet value or a facet label stand in. The rungs are the stated rule, up to
  two rules one term narrower (nearest to half its reach), and the broader halves of a two-chip statement. With nothing said the ladder
  offers one reason at a time, smallest reach first. A `mentions` term needs a word of four letters or more from the note that at most a
  quarter of the items contain. Filler words never produce a rule.
- **Dispute ways out.** Narrowing tries every unused facet and offers the two rules that keep the most of the disputed rule, then the
  revision, then retiring it. A long value list is phrased by what it leaves out ("severity is not medium"). A way out is a change to
  the current run, so a refused change that moves to another run (`rebase`) gets none.
- **Card order.** A batch shows disputes and rule checks, then new ground, then spot checks, then the left-out candidate.
- **Typed choice fields** on a claim (`Literal`, for example `backing`) are facets the expert can cite and cannot edit.
- **A kept claim keeps its example.** When the expert keeps a claim, no rule decides the example that holds it. A rule that would leave
  that example out counts the kept claim as an exception. The usual exception limit then decides whether the rule is disputed or, for a
  new rule, refused. The refusal offers the revision as a way out.
- **A kept example.** The mirror case cannot be honoured, because an example with no claim cannot ship. A kept example that ends empty
  is an exception to every claim rule that leaves out one of its unjudged claims. It counts toward the same limit, so such a rule is
  refused when new and disputed when old. `RuleException.stands` is False for it, and the page says that a keep on an example does not keep
  its claims. The page does not let the reviewer keep an example that is already empty. It asks them to keep one part.
  `Proposal.cases_emptied` counts the unjudged examples a proposal empties, which are among `flips`. `Proposal.kept_emptied` counts the
  kept examples it empties, which are not. The page adds the two when it says how many examples leave. `Proposal.cases_returned`
  counts the unjudged examples that were empty and come back, which are among `flips`. The sentence on earlier judgements says where a
  kept example ends ("ends with no claim and is not in the set"), because such an example can have been out already under an older rule.
  The row of that keep says only what holds for a proposed rule, a refused rule and a rule in force alike: the keep is on the example,
  the rule is about its claims, and a keep on a claim holds against a rule. The outcome badge on the row says where the example is.
- **Rulings on rejected items.** "In" on an item the gates rejected (`can_include` false) is a waiting ruling. This holds for a rejected
  example with no claims too. It goes to the hand-off and does not change the set.
- **Same-value edits.** An edit that sets a field to the value it already has is no edit. It does not make a version or a dispute, and
  the judgement is stored without it, so a later re-mine cannot turn it into a real edit.
- **Correctable fields come from the spec.** The label section of the spec declares which claim fields a reviewer may correct and the
  allowed values (`label.choices()`). All declared values are offered, also ones no mined claim has. A category the miner drops is not
  offered. Other claim text is prose or evidence and is never a facet. The workbench holds no field names of any workflow.
- **Facets with one value.** A facet with one value in a pool is not listed and gives no chip. Each item still keeps its value, so a
  rule carried over a re-mine keeps matching.
- **Pool format number.** The run fingerprint includes `POOL_FORMAT`. When the import derives items differently, an open review sees a
  re-mined run and rebases, with the diff shown. A snapshot that a review was written against is never rebuilt under it.
- **Exports match the log.** Each export folder has a record beside it (`exports/v<N>.json`) with the dataset digest and the export
  settings, the export summary, and a sha256 of every file. The checksums are taken from the scratch folder before it is moved into
  place, so the record describes the files that were written. A folder is reused only when the record and the files match. A folder
  with a missing or changed file is written again. The old record is removed before the new files arrive, and the folder must hold
  exactly the files the exporter returned, so a record never stands beside files it does not describe. A preview writes nothing. The
  folder of a version holds its newest export. A commit of any export of that version checks the folder against the newest one and
  repairs it, so a retry of an older export never puts older files back. Start-up does the same. An export is written before its
  change is appended, so an export the exporter rejects saves nothing. When the append then fails, the export is removed, and an
  earlier export of that version, which the log holds, stays or is written back. Start-up removes any `v<N>` folder or record in
  `exports/` that the log does not hold, and lists a problem when it cannot.
- **Preview equals commit** in every field except the clock time of a judgement that the change itself adds. That judgement does not
  exist until the commit. A preview answers a used change id the way commit does.
- **Lanes.** A lane remembered from a served batch is used once. A later revision of the same item is a direct judgement.
- **Open audit work** survives a second re-mine until the expert has looked at it.
- **Errors.** The log file is created and its folder synced before the first line is written. A line that fails to write or sync is
  cut back off the file, and the change is reported as not saved. When the cut also fails, the message says the change may or may not
  have been saved and that a restart shows which. The workbench refuses writes after either error until it is started again. A failure
  after the append is reported as saved. A file close that fails changes neither result, because the line is synced or cut back by
  then. This holds for the lock file too. A flush falls back to a plain `fsync` only when the file system answers that it has no
  full flush. Any other flush error is a failed write. Each start-up repair runs on its own and a failed one is listed as a problem.
- **A log from an older engine.** Start-up replays the log through the current rules. A rule this build refuses can sit in a log that
  an older build accepted. Then the workbench does not start, and it names the line. There is no lenient replay and no log migration.
- **One-item rules are refused.** A new rule must match at least two items. One item is a judgement.
- **Change ids.** The same id with the same body returns the first receipt. The same id with another body is refused as stale.
  The export part of a receipt describes the folder as it is now, so after a newer export of the same version it names the newer files.
- **Three more additive fields.** `Row.ships` and `Part.ships` say whether an item is in the exported set (a kept claim does not ship when
  every example it is on is left out). `Proposal.revises` names the earlier judgements a "revise" way out replaces, so the page can show
  them before the expert applies it.
- **Four fields from the trail review.** `Flip.ships`, `RuleException.stands`, `Diff.edits_dropped` and `Diff.rewritten`, all described
  above. The signature list and the wire shapes earlier in this document predate them.
- **A refused pair of rules.** A preview that is refused lists the exceptions of every rule the change adds, read against all of them
  together, so an example that two new rules empty between them is named. When the change also moves to a new run, they are read
  against that run.
- **One example, two rules.** The engine lists an example once under each rule that empties it. The page counts it once. When one
  rule empties it and another only disagrees with it, the page shows the one that empties it.
- **Known gaps, not fixed.** With one unjudged family left, an item queued after a re-mine is served as a spot check without its
  reason. A Python caller can change the nested `edits` of a judgement on a returned card (the HTTP API cannot). A correction that a
  later run mines as the corrected value turns an earlier failed spot check into a kept one. The "revise" way out of a disputed rule is
  not offered when the earlier judgement holds a correction the run cannot apply.
- **Start-up repair.** Opening a run rewrites any missing export folder and the hand-off file from the log, and rebuilds a pool snapshot
  that recorded problems.
- **Server.** One thread per connection with a lock around the dataset, a 30 second idle timeout, and a JSON error for every failure.
- **Examples that share a title.** One episode can give several examples, one per state. Their headings end in `example N of M`, in
  state order. Only the example's own heading carries the suffix. Claim headings and the words used for the `mentions` facet do not.
  `POOL_FORMAT` is 4.
- **Two claim counts.** The header and `ExportInfo.claims` count each claim once. `ExportInfo.listed` counts the answers the files hold.
  A claim that belongs to two exported examples is written under both, so `listed` can be larger.
- **Passing over a card.** `next_batch` takes the cards the reviewer skipped for now and does not serve them, except for a contested
  rule. The page sends them with `GET /api/batch?skip=<key>`. They are kept in the page only. When nothing else is left, the queue
  starts again.
- **A rule nothing supports.** The rule list marks a rule that no judgement agrees with and asks the expert to judge one of its items
  or retire it.
- **Not built.** The hand-off does not clear when a re-mine fulfils a note. The log's hash chain detects a torn write, not deliberate
  tampering. A change to the engine's rules of admission can make an older log fail to replay, and there is no migration (no version
  was released before this one). A facet with more than the listed number of values folds the rare ones into "other", so a rule on a
  value that becomes rare after a re-mine can stop matching it. A cache repaired after a review has started needs a new review.

## Open questions and risks

- A ruling needs a small miner change: an input that puts the expert's ruling in that episode's label ask and refuses a reply that drops the
  draft. Is "the expert ruled it in" an admissible `backing`, next to `person` and `corrected`?
- Are 12 rules and one exception per four confirms the right numbers, and should they be settings in the log?
- Can `source.pin` and `check_static` run for about 390 unselected control candidates offline in a few seconds? If not, should a candidate be
  gated when the expert first asks to keep it?
- Should "Keep example" pin every claim on the card, or only the case and the claims the expert opened?
- Is trust on spot cards since the last rule change too strict for a 79-case set, where full review is 16 batches?
- The existing eval UI contract says not to start a second viewer. Is this a separate app, or should (c) be a mode of that viewer?
- Is an unauthenticated `--reviewer` name enough for "a review references the reviewer"?

## Next implementation step

Land `model.py`, the `core.py` stubs and a synthetic `demo_pool()`, then write the property tests for F and B against `step` before any other
body is filled in.
