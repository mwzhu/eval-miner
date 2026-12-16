# Eval workbench: design brief

## What we are building

A local web app, the "workbench", that sits on top of a finished eval-miner run.

A domain expert who does not write code opens it. They see a small batch (k=5) of examples from the
mined eval set. For each example they give feedback, by picking options or by typing a sentence. The
system turns that feedback into changes to the dataset. They repeat until they trust the set, then
export it. Think "Cursor for eval-set curation": each piece of feedback becomes a proposed diff to the
dataset that the expert can inspect and confirm.

The eval owner named the two hard engineering problems:

1. **Forgetting.** A later change must never silently undo earlier feedback.
2. **Bloat.** Accumulated feedback must not grow into an unreadable pile of special cases.

Their words: "the human only sees a clean eval viewer to visualize the dataset, and a text box to give
feedback. The system handles everything in the backend."

## Hard constraints

- **No model at runtime by default.** The machine has no API key and no signed-in model CLI. Every core
  flow must work with code alone. A model may be plugged in later through the existing port in
  `src/evalminer/llm.py` (`Ask(purpose, prompt, reply_model, check)`; backend `batch` writes asks to
  files and reads answers back; backend `exec` pipes an ask to a command). Design the slot. Do not
  depend on it.
- Python 3.11+. Dependencies are `pydantic` and `pyyaml` only. The server uses the standard library.
  The UI is static HTML, CSS and plain JavaScript. No build step, no CDN, no framework.
- **Workflow-generic.** The miner supports any workflow through a spec. The workbench core must not
  hard-code fields of one workflow. Two existing runs must load with no code change: one whose claims
  are findings (several per case, with severity and category) and one whose claims are verdicts (one
  per case, `value` is `approve` or `request_changes`).
- One local user, one process. State must survive a restart. Losing a verdict is the worst failure.
- The curated set must be exportable through the existing `Exporter.write(admitted, out_dir, run_info)`
  so the consumer's file format stays exact.
- Vocabulary to stay compatible with (from an existing eval UI contract in the company): a review
  references the exact case, the dataset version and the reviewer. "Accept" means the example is
  suitable for the eval, not that a model answered it correctly. Applying changes creates a new
  immutable dataset version. Intake feedback improves future examples and is a separate loop from
  optimizing a skill against a frozen dataset.

## What exists

Pipeline: `spec.yaml -> source.discover/load -> Episode -> drafts -> label -> rounds -> gates -> exporter.write`.

Read these files for the real types: `src/evalminer/timeline.py`, `cases.py`, `mining.py`, `run.py`,
`sources/__init__.py`, `exporters/__init__.py`, `llm.py`, `store.py`, `cli.py`.

**Do not open `runs/`, `~/.cache/evalminer` or `.audit/`.** They hold private data. Everything you
need about their shape is below.

A finished run directory holds:

- `spec.lock.yaml`: the full spec the run used.
- `episodes.json`: `{"source": {...}, "ids": ["<episode id>", ...]}`.
- `ledger.jsonl`: one `LedgerRow` (see `cases.py`) per case slot or skipped episode.
- `out/`: the exporter's output.

Example ledger rows (synthetic content, real shape):

```json
{"episode_id": "acme--infra--101", "status": "admitted", "reason": "", "case_id": "acme--infra--101--aaa111", "state_id": "aaa111",
 "pin": {"repo": "acme/infra", "head_sha": "aaa111", "base_sha": "bbb222"},
 "claims": [{"kind": "finding", "id": "f-7ed254061a01", "cites": ["t-900"], "title": "Bucket policy allows public read",
   "statement": "Bucket policy allows public read\n...trigger, impact, feasible correction...", "severity": "high",
   "category": "security_safety", "quote": "this statement grants s3:GetObject to principal *", "corrected_by": "ccc333",
   "backing": "corrected", "evidence_urls": ["https://example.test/pull/101#discussion_r900"]}],
 "dropped": [{"draft": "t-901", "reason": "request for automated tests only; claims no defect in the change"}]}
{"episode_id": "acme--infra--102", "status": "skipped", "reason": "all drafts dropped", "case_id": null, "state_id": null, "pin": {},
 "claims": [], "dropped": [{"draft": "t-910", "reason": "no later change could have fixed it"}]}
{"episode_id": "acme--infra--103", "status": "control", "reason": "", "case_id": "acme--infra--103--ddd444", "state_id": "ddd444",
 "pin": {"repo": "acme/infra", "head_sha": "ddd444", "base_sha": "eee555"}, "claims": [], "dropped": []}
{"episode_id": "acme--infra--104", "status": "rejected", "reason": "verify: no claim supported", "case_id": "acme--infra--104--fff666",
 "state_id": "fff666", "pin": {...}, "claims": [], "dropped": [{"draft": "t-920", "reason": "unsupported: the thread does not show ..."}]}
{"episode_id": "acme--infra--105", "status": "skipped", "reason": "control candidate not selected", "case_id": null, "state_id": null, "pin": {}, "claims": [], "dropped": []}
```

Verdict-shaped claim: `{"kind": "verdict", "id": "v-f8dc", "cites": ["rv-55"], "value": "approve", "evidence_urls": ["..."]}`.

Sizes from the real findings-shaped run, so you can size things:

- 591 episodes, 612 ledger rows.
- 79 admitted cases and 10 control cases (cases with no finding, chosen from 403 candidates).
- 138 labelled findings: 125 on admitted rows, 13 on rejected rows.
- 173 dropped drafts, each with a reason string. 79 were dropped by code for one of 3 fixed reasons
  ("no later change could have fixed it", "no outside person raised it and nothing corrected it",
  "raised on an unknown state"). 94 were dropped by the labelling model with a free-text reason.
- Finding fields that vary: `severity` (critical, high, medium, low), `category` (3 values), `backing`
  (`person` 22, `corrected` 116), `cites` (1 to 3 draft ids), `corrected_by` (a state id or null).
- The verdict-shaped run has 501 admitted cases with one verdict claim each.

Not stored in the ledger: the `Case` object (visible events, family id, revision time) and the thread
text of drafts. Both can be recomputed offline. `make_source(spec.source, cache_dir).load(episode_id)`
returns the full `Episode` from the on-disk cache: events with body, url, actor (kind `person`,
`agent` or `system`), unit (file path), thread id; states with per-unit change text. `mining.drafts`,
`mining.build_case` and `source.pin` rebuild drafts and cases from an episode and the spec.

Only a re-run of the miner can produce label text for a draft that was never labelled (that needs the
model), or apply a spec change (evidence selectors, cut strategy, label prompt rules). A re-run replays
from caches in seconds when the prompts are unchanged.

## Questions your design must answer

1. **Unit of review and pool.** What does the expert judge: a finding, a case, a dropped candidate?
   What is the full population the dataset is drawn from, and how is it built and cached?
2. **Feedback model.** What kinds of feedback exist (accept, reject, amend, "this was wrongly left
   out", other)? How are reason options and free text represented?
3. **From one piece of feedback to a dataset change, without a model.** How does the system generalize
   one judgement to the rest of the set, and how does the expert confirm the blast radius? Where does
   a model slot in later for free text?
4. **Persistence and versions.** What is the single source of truth on disk? What is a dataset
   version? How is a restart safe?
5. **No forgetting.** State the invariant precisely. Say where it is enforced so that no code path can
   skip it. Say what the expert sees when a new change conflicts with an old verdict.
6. **No bloat.** State the invariant precisely. How does the rule set stay small and readable after
   200 pieces of feedback?
7. **Which k examples next, and when to stop.** How are the next 5 chosen? What number tells the
   expert the set is good enough?
8. **Feedback that needs a re-mine.** A wrongly dropped candidate has no label text. A spec-level
   complaint ("stop taking bot comments nobody acted on") changes mining. How are these represented
   and handed off?
9. **HTTP API and screens.** Endpoints with request and response JSON. Which screens, and what is on
   each.
10. **Export.** How the current version becomes `Admitted` objects for `Exporter.write`.
11. **Module map and ownership.** Files under `src/evalminer/workbench/`, such that three builders can
    work in parallel on (a) the pure core, (b) the server and CLI, (c) the UI, meeting at one contract.

## What to produce

One design package, at most 350 lines:

- Prose shaped per the rationale template: Problem, Usage (caller's view), Shape, Tradeoffs accepted,
  Alternatives considered, Open questions and risks, Next implementation step. Leave "Synthesis
  decision" and "Implementation reconciliation" empty.
- A Python type sketch: the core types and public function signatures, with `raise NotImplementedError`
  bodies and one-line docstrings that state invariants.
- The HTTP API as a table, with the JSON shape of each response.

Write the caller's usage first: what the expert does on screen, and the two or three calls the server
makes into the core. Derive the types from that.
