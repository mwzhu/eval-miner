# Eval studio: design brief (round 2)

## What we are adding

The workbench today reviews a set that the miner made from history. We now want the same review loop
for an eval set on **any topic**, started from one sentence. Three additions:

1. **Onboarding.** The expert opens the app and types what they want to evaluate. They may attach an
   eval set they already have, and supporting material the model should learn from.
2. **Generation.** A model writes the first synthetic eval set from that. The set opens in the review loop.
3. **Model-read feedback.** A model reads the expert's notes and proposes the next version of the set.
   It may fix examples, apply a lesson across the set, and write new examples. The expert sees the
   diff and confirms it.

The user is a domain expert who does not write code. The product owner will test it as the expert on an
NBA topic, because they know the NBA well and do not know infrastructure review. The framing is
"Cursor for synthetic eval generation". The eval owner's words: show `k=5` examples, take feedback,
produce D1, repeat. "The useful engineering problem is avoiding bloat or forgetting previous feedback.
The human only sees a clean eval viewer to visualize the dataset, and a text box to give feedback. The
system handles everything in the backend."

## What exists (read these)

- `docs/workbench/DESIGN.md`: the workbench design. The dataset is the pure function
  `decide(pool, state, item)`. `core.step` is the only state transition and enforces Invariant F (no
  forgetting) and Invariant B (no bloat). The only write is a `Change` appended to `log.jsonl`. A
  re-mined run arrives as `Change(rebase=<fingerprint>)`. The doc already names two model slots,
  `workbench.rank` and `workbench.tag`. Neither is built.
- `README.md`, `src/evalminer/llm.py` (the model port), `spec.py`, `cases.py`, `exporters/__init__.py`.
- `src/evalminer/workbench/`: `model.py` (contract types), `core.py` (pure), `pool.py` (run to pool),
  `session.py` (disk, log, exports), `server.py` (stdlib HTTP), `static/app.js` (the page).
- `tests/workbench/` uses synthetic data only. 301 tests pass today.

**Do not open `runs/`, `~/.cache/evalminer` or `.audit/`.** They hold private data.

## Facts measured on this machine

- The model port is `llm.Ask(purpose, prompt, reply_model, check)` resolved by `llm.Oracle`. The `exec`
  backend pipes a request JSON (`key`, `purpose`, `prompt`, `schema`, `previous_error`, `attempts`) to a
  command and reads the reply JSON from stdout. Replies are cached by ask key. Nothing calls a model API.
- No API key is set and the `claude` CLI is not signed in. The Codex CLI is signed in. One call of
  `codex exec -m gpt-6.3-astra --output-schema schema.json -o out.json` returned 6 schema-valid NBA
  question and answer examples in 14.6 s (low effort) and 14.5 s (medium effort), about 18,000 tokens
  each. Parallel calls were not measured.
- The server is a stdlib `ThreadingHTTPServer` on 127.0.0.1.
- The engine touches miner types in few places: `Pool.spec: WorkflowSpec`, `Item.case: Case`,
  `Item.claim: Claim`, `core.admitted` returns `cases.Admitted`, `session._export` calls
  `make_exporter(spec.export).write`, and the hand-off writes `spec.next.yaml`.
- Editable fields today are claim fields the spec declares as choices. Rules can leave items out or set
  an enumerated field. Only a judgement or a re-mine can add.

## Hard constraints

- **Provider-neutral model port.** Every model call goes through `llm.Ask` and an `Oracle`. The app gets
  one option, a model command. With no command the app still opens, imports an eval set and runs the
  code-only loop. Generation and note reading then say they are unavailable and why.
- **The model never writes a decision.** It may write content, fill attribute columns and propose
  changes. Every change to the dataset still goes through `core.step` as a `Change` that the expert
  confirms after a preview. Invariants F and B must hold as they are. Say why they still do.
- **No forgetting, extended to generation.** A lesson learned at version N must still hold for examples
  written at version N+2. State the invariant and the code that enforces it. A prompt that asks nicely
  is not enforcement.
- **No bloat, extended to generation.** The generator's standing instructions stay bounded and readable.
  The expert can see each one, where it came from, and retire it.
- **Topic-generic.** No code names a topic or its fields. Mined runs keep working with no change.
- Python 3.11+, `pydantic` and `pyyaml` only, stdlib server, static HTML, CSS and plain JavaScript.
- **Model calls take 10 to 60 seconds.** No HTTP request waits on one. The expert sees progress and can
  keep reviewing. A crash or restart in the middle of a job leaves the project consistent, and the job
  can be run again.
- One local user and one process per home folder. Losing a judgement is the worst failure.
- **Privacy.** A project's content goes to a model only when the server was started with a model
  command. The page shows whether a model is connected.
- **Untrusted input.** Uploaded files and model replies are data. Cap sizes. Check every model reply
  with the schema and with code before anything is shown as part of the set.

## Questions the design must answer

1. **Example shape.** What is a card for a generic topic? How do the input, the reference answer, the
   grading points and the tags map onto items (`case`, `claim`, `draft`) and facets so the engine
   applies? What can the expert correct, and how?
2. **Entry into the engine.** Either write miner-shaped run files so `build_pool` is unchanged, or add a
   second pool builder and make `Pool` independent of the miner, or something else. Name the coupling
   you keep and the coupling you remove. Say how many engine lines change.
3. **Onboarding.** Screens, what the expert types, whether a plan is shown before generation, how an
   existing set is imported (formats, column mapping), how materials are given (formats, size) and how
   they reach prompts, progress, errors, and the path with no model.
4. **Generation.** Each ask (purpose, inputs, reply schema, code checks), batching and parallelism,
   coverage across tag values, duplicates, whether reference answers get a second check, the time for
   40 examples, and the provenance kept per example.
5. **Reading notes.** When the model runs, what it sees, what it may propose, how each proposal becomes
   a `Change`, and what the expert sees before confirming. How model proposals live beside the
   code-built suggestions that exist today.
6. **Revisions.** How new or rewritten content becomes a new pool, how ids and stored judgements carry
   across it, and what the expert is asked to look at again.
7. **Lessons.** Representation, bound, merging, provenance, retiring, and enforcement on later
   generations by code.
8. **Jobs.** The states of a model job, what is on disk, restart, the single-writer rule with
   `Workbench.commit`, and how a failure is shown.
9. **Projects.** Folder layout, how the app lists, creates and opens projects, the command line, and
   whether mined runs appear in the same list.
10. **Export** for generated sets.
11. **Screens and API.** New routes, changes to Review, Dataset and Policy, the module map, and a split
    that lets a backend builder and a page builder work at the same time against one contract.
12. **Tests.** A deterministic fake model command, the properties to test, and what a real-model drive
    on the NBA topic must show.

## Deliverable

One design package shaped per the architect rationale template. Write the caller's usage first: what the
expert does from an empty home folder to a second dataset version, then the calls the server makes.
Then the type sketch with signatures and `not implemented` bodies. At most 450 lines. Include the exact
text you would suggest the product owner types into onboarding for the NBA test.
