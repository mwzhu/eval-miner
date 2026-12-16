# Eval miner design

## What it does

You give it a workflow spec. It reads the history of people doing that workflow, and writes an
eval set in the format an existing eval tool reads.

A past occurrence of a workflow is a timeline. What existed before a person acted is the case
input. What the person did is the reference answer. What happened afterwards confirms the
answer. A model may restate and filter that evidence. It may never add ground truth.

```
spec.yaml -> source.discover/load -> Episode
          -> drafts          evidence the labeller must account for
          -> label           claims bound to drafts (model restates, code checks)
          -> rounds          which state to pin, chosen after labelling
          -> gates           size, no_leak, verify
          -> exporter.write  consumer format
```

## Contract files (frozen)

These files define every type that crosses a module boundary. Do not edit them. If one is
wrong, say so in your report.

- `src/evalminer/timeline.py`: `Episode`, `State`, `Event`, `Actor`.
- `src/evalminer/cases.py`: `Draft`, `Finding`, `Verdict`, `Dropped`, `Case`, `Admitted`, reply models.
- `src/evalminer/spec.py`: `WorkflowSpec` and `load_spec`.
- `src/evalminer/sources/__init__.py`: `Source` protocol, `make_source`, registry.
- `src/evalminer/exporters/__init__.py`: `Exporter` protocol, `make_exporter`, `render_template`, `Expected`.
- `specs/*.yaml`: the two workflows.

## Rules the core enforces

### Drafts (`mining.drafts`)

1. Apply `spec.actors` overrides to every actor first (id match, exact).
2. Ignore every event at or after `episode.closed_at`, and every event whose `edited_at` is
   after `closed_at`. Later edits can carry hindsight.
3. An event is evidence when it matches `spec.evidence` (kind, actor kind, attrs, owner rule).
   `system` actors never match.
4. Events that share a `thread` form one draft. Only the thread's first event must match the
   selector. Later events in the thread ride along as replies, whoever wrote them. An event
   with no thread is its own draft, with the event id as the draft id.
5. A draft whose opener has no `subject` is dropped with reason `raised on an unknown state`.
6. `candidates` are the states after `raised_on`, in order, whose `changes` contain the
   draft's `unit`. A draft with no unit has no candidates.

### Findings (`labelling`)

One model ask per episode that has drafts. The prompt is `spec.label.prompt` with `{episode}`
replaced by a rendering of the drafts, and `{severities}` and `{categories}` filled in. The
rendering shows, per draft: id, unit, anchor, the state it was raised on, each event (actor id,
actor kind, time, body), the opener's `attrs.diff_hunk` when present, and each candidate state
(id, summary, its change text for that unit, truncated).

Before asking, drop drafts that can never be admitted: the opener is an `agent`, or is the
episode owner, and the draft has no candidates. Reason `no later change could have fixed it`.
An episode whose drafts are all dropped this way needs no ask.

The reply is checked by code. Any failure rejects the whole reply, with the reason, and the
ask goes back to pending.

- Every draft id appears exactly once across all `cites` and `dropped`. No unknown ids.
- `quote` is a substring of the opener body of one cited draft, after collapsing whitespace
  in both. It has at least 8 words.
- `corrected_by` is null or one of the `candidates` of a cited draft.
- `severity` and `category` are in the spec's lists.
- `statement` has five lines with the three required line prefixes.

Then each finding gets its `backing`, or is dropped.

- `person`: an opener of a cited draft is a `person` who is not the episode owner.
- `corrected`: `corrected_by` is set.
- Neither: dropped, reason `no outside person raised it and nothing corrected it`.
- A finding whose category is in `drop_categories` is dropped, reason `category <name>`.

Finding id is `f-` plus the first 12 hex of sha256 over the sorted cited draft ids.

### Verdicts

No model. Each draft becomes a `Verdict` whose value is
`spec.label.values[opener.attrs[spec.label.value_attr]]`. Drafts whose attr value is not in
`values` are dropped.

### Rounds (`mining.rounds`)

A claim holds at state `s` when some cited draft was raised at or before `s`, and `s` is
before `corrected_by` (when set). Measured on 11 hand-built cases: every hand-chosen pin is a
state on which a kept concern was raised. So candidate states are the states on which a cited
draft of a surviving claim was raised.

`best_round` ranks candidates by this key, best first:

1. An outside person (not owner, kind `person`) opened a cited draft of a claim on `s`.
2. Number of claims that hold at `s`.
3. Number of claims with a cited draft raised on `s`.
4. Most severe claim raised on `s` (position in `spec.label.severities`).
5. Earlier state.

`first_evidence` picks the state of the draft whose opener is earliest. The case carries only
that draft's claim.

Take the top `max_per_episode`. The case's claims are the claims that hold at the chosen state.
Each chosen state is its own case, so one episode can give several cases. They share a family.

### Cases

- `Case.id` is `f"{episode.id}--{state.id}"`.
- `pin` comes from `source.pin`. `Unpinnable` rejects the case with that reason.
- `revision_at` is the state's `at`.
- `visible` is the events whose kind is in `cut.visible_kinds`, before the pinned state's
  successor existed, minus every event that belongs to any draft.
- `family_id` is the first match of `family.pattern` in `episode.attrs[family.attr]`, else the
  episode id.
- `attrs` copies only `cut.case_attrs`.
- An episode whose drafts were all dropped is skipped. It is never a control.

### Controls

An episode is a control candidate when it has no drafts at all (before any dropping), ended in
one of `controls.terminal`, has an event matching `controls.require`, and none matching
`controls.forbid`. The pin is the latest state a `controls.require` event was made on, so a
control never claims a revision nobody looked at. With no such state the episode is not a
control. Pick up to `controls.max`, ordered by sha256 of
the episode id, so the choice is stable and not biased by date.

### Gates

- `size`: `source.material` for the claim units (all units for a control) must fit the limits.
- `no_leak`: the exporter's `render_input(case)` shares no run of more than
  `max_shared_words` words with any claim's title, statement or quote. Also structural: the
  pinned state is before every `corrected_by`.
- `verify`: one model ask per case. `{case}` renders each claim (id, statement), its evidence
  (thread text, correcting change) and the material at the pin. A claim that comes back
  unsupported is removed. A case left with no claims is rejected. A missing claim id in the
  reply rejects the reply.

A gate that cannot decide blocks the case. It never passes by default.

## The model port (`llm.py`)

`Ask(purpose, prompt, reply_model)`. Key is sha256 over purpose, prompt and the reply JSON
schema. `Oracle.ask(asks)` returns, per ask, a parsed reply, `Pending`, or `Failed(reason)`.

Two backends.

- `batch`: writes `llm/pending/<key>.json` with `{key, purpose, prompt, schema, answer_path,
  previous_error, attempts}`. Anyone, person or agent, writes a JSON object matching the
  schema to `answer_path` (`llm/answers/<key>.json`). The next run reads it. An answer that
  fails the schema or the code checks moves to `llm/rejected/<key>.<n>.json`, and the ask goes
  back to pending with `previous_error` set. After 3 attempts the ask is `Failed`.
- `exec`: runs a command per ask. The request JSON goes to stdin. The reply JSON comes from
  stdout. Same checks, same attempt limit.

Accepted answers are also stored in the shared cache by key, so a new run dir reuses them.

## Run (`run.py`)

`run(spec_path, run_dir, llm, llm_cmd, cache_dir, limit) -> RunResult`. A run is a pure
function of the spec, the frozen episode id list and the caches. There is no progress state.
Running again after answering pending asks continues. Running again with nothing new changes
nothing.

Run dir layout:

```
spec.lock.yaml   episodes.json   llm/{pending,answers,rejected}/   PENDING.md
ledger.jsonl     report.md       report.json                        out/
```

- `episodes.json` freezes `source.discover()` on the first run.
- `ledger.jsonl` has one row per episode: status (`skipped`, `rejected`, `pending`,
  `admitted`, `control`), reason, case id, claim count, dropped drafts with reasons.
- `report.md` has counts by status and reason, the admitted list, and an actor census: every
  actor id seen, its kind, how many events and how many drafts it opened. The census is how a
  spec owner finds accounts to classify in `spec.actors`.
- `out/` is written only when nothing is pending. Write to a temp dir, then rename.

Exit codes: 0 done, 75 model asks pending, 3 nothing admitted, 2 bad spec or usage, 1 error.

CLI: `evalminer run SPEC --run-dir DIR [--llm batch|exec] [--llm-cmd CMD] [--cache DIR] [--limit N]`
and `evalminer compare RUN_DIR --expected PATH`.

## Privacy

Mined text is private. Run dirs and caches stay out of git (`runs/`, `~/.cache/evalminer`).
Tests use synthetic episodes only. Never put real review text, diffs or labels in the repo.

## Why these choices

| Choice | Alternative | Why |
|---|---|---|
| One generic timeline core, workflow is a spec | A code recipe per workflow | A second workflow must need no code. Temporal rules live in one place. |
| Pin chosen after labelling | Pin from raw thread counts | Measured: raw-count rules matched 4 of 8 and 3 of 8 hand pins. Which concerns survive decides the pin. |
| Candidate corrections offered, model picks, code checks membership | Core picks the first overlapping change | An unrelated first edit must not hide the real fix. |
| Owner threads count when a later change corrected them | Exclude the owner | Measured: 3 of 12 hand-built cases come from threads the PR author opened. |
| Two rounds per pull request in the infra review spec | One round | Measured on 10 hand-built cases: one round matched 8 pins, two matched 10. Fitted on those cases, not tested on others. |
| Batch file backend for model calls | Direct API client | Any agent or person can answer. No credentials in the tool. |
| Recompute everything from caches each run | A persisted stage machine | One source of truth. Spec edits invalidate by key. |
