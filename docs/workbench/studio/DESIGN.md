# Eval studio: design (synthesized)
The model is a second miner. A model job writes a run folder. A revision is a re-mine. A lesson is a rule. The engine sees pools and `Change`s, as it
does today. No line of `core.py`, `model.py` or `pool.py` changes, and no existing test changes.

## Synthesis decision

**Base: the Fable candidate.** The model is a second miner, a revision is a re-mine, and a lesson is an engine rule. It won on four points.
(1) It changes no line of `core.py`, `model.py` or `pool.py`, so the 301 tests and both invariants keep their proofs. The Astra candidate adds a
lesson book to `core.State` and a new check inside `core.step`. (2) A lesson about meaning becomes a yes or no column that the model fills and an
ordinary rule over it, so the expert's own judgements test the lesson and the audit lane samples it. The Astra candidate enforces only literal,
format and count tests by code, and asks the expert to confirm every new example by hand for any lesson about meaning. (3) An example's id is the
hash of its text, so a judgement can only apply to text the expert saw, with no renewal step. (4) Its contract is one read model and ten routes.

**Grafted from the Astra candidate.** See the amendments. Mined runs stay out of the studio. Model calls are bounded and never run at start-up.
Each lesson says what enforces it. The export can be imported again. Hand-off words for the miner are hidden on a studio project.

**Rejected from the Astra candidate.** The executable test language and human checkpoints (too narrow for the notes an expert writes, kept as a
follow-up for format lessons). Stable ids with renewal of judgements on a rewrite (more state for the same guarantee). "First five" in place of a
plan step (a five-example set is not a set, and the plan is where the expert fixes the tags). A preview ticket (the engine's change id and stale
base already bind a preview to its commit).

## Amendments (binding)

These override the text below where they differ.

1. **No mined runs in the studio.** Drop `links.json`, `NewProject.run_dir` and the `mined` project kind. `evalminer serve --run-dir` is unchanged.
   The studio home lists only projects under `<home>/projects/`.
2. **Bounded model calls.** A job calls the model through `llm.Oracle(backend="exec")`, one `Oracle` per worker thread, each with its own
   attempt folder under `studio/jobs/<id>/llm-<run>/`, all over one shared reply cache. Each call has a 180 s limit, the process group is killed
   at the limit, and stdout over 1 MB is refused. Add this as an opt-in to `llm.Oracle`. The miner's default path does not change. Start-up never
   calls a model. A rerun of a job id uses a fresh attempt folder, because failed attempts stick per folder.
3. **The adapter.** `python -m evalminer.models.codex_cli` answers one ask with the Codex CLI. The app option is `--model-cmd`. `ModelInfo.label`
   is the command with its path stripped. With no command, `ModelInfo.connected` is false and `why_not` says how to start with one.
4. **What enforces a lesson.** The Policy screen and the proposal mark a rule "Checked by code" when its terms are tags or derived facets, and
   "Read by the model" when a term is a check column. The page derives this from `Plan.checks`.
5. **Onboarding.** The plan step is shown. The count defaults to 40 with quick picks 20, 40 and 80. The first set is version 0 with no confirm.
   The page offers a few sample sentences as text to click. No code path depends on them.
6. **Export.** `examples.jsonl`, `examples.csv` and `dataset.json`. A test imports `examples.jsonl` again and gets the same examples.
7. **Proposal parts.** `fix`, `lesson` and `new` are required in the first build. `plan` is optional and may ship later.
8. **Material is text only.** `.txt`, `.md`, `.csv`, `.json` or pasted text. No PDF, no URL fetch.
9. **Studio words.** On a studio project the page hides the miner hand-off. A note about the whole set is called "a note for the next version".
10. **Contract ownership.** `src/evalminer/studio/model.py` is written first and is the contract. The backend owner may add a field when the
    build needs one and must list every such change under "Implementation reconciliation". The page owner does not edit it.
11. **Parallel calls.** `PARALLEL = 4` and `BATCH = 8`. Four parallel calls of the Codex adapter returned 20 examples in 12.7 s (measured).


## Problem
We want the review loop for a set that a model writes from one sentence, and a model that reads the expert's notes and proposes the next version. Four
facts make the shape hard. (1) The engine is typed on miner payloads (`Case`, `Claim`, `WorkflowSpec`). (2) Its rules can only leave an item out or
set a listed field, so new text can enter only as a new pool. (3) A model call takes 10 to 60 s, and the only writer is `Workbench.commit` on a
request thread. (4) A lesson must bind text that does not exist yet, but invariant B refuses a rule that changes nothing now. Constraints we keep:
`core.step` is the only state transition, the 301 tests stay untouched, no code names a topic, and every model call goes through `llm.Ask`.

## Usage (caller's view)
### What the expert does, from an empty home folder to version 1
1. `evalminer studio --model-cmd "python scripts/codex_ask.py"`, then opens `http://127.0.0.1:8765`. The home folder is empty, so the page shows one
   box, "What do you want to evaluate?", two file areas (an eval set you have, material to learn from) and a chip "Model connected: codex_ask.py".
2. She types the sentence, drops `cba-summary.md` and clicks **Draft a plan**. After about 15 s she sees the plan: the task, the answer style, the
   tags (`difficulty` with 3 values, `area` with 4) and "40 examples". She renames one tag value and clicks **Write 40 examples**.
3. The progress line shows "Writing examples 16 of 40. Checking answers 8 of 40." After about a minute she opens the set. This is version 0.
4. A card shows the question, the reference answer with its grading points, a dropdown per tag, **Keep in set**, **Leave out** and one text box. She
   leaves one out and types "Wrong. The second apron started in 2023-24." She corrects a tag on another card. In the box for the whole set she types
   "Stats questions must name the season." Every judgement is on disk before the page answers.
5. She clicks **Propose next version (3 notes)** and keeps reviewing. A chip shows the job. After about a minute it says "Ready".
6. The proposal lists what the model did with each note: "Rewrote 1 example" with the old and new text, "New lesson: leave out every answer where
   names the season is no. 4 examples leave. None of your judgements disagrees", "6 new examples for area is salary cap", and "Not acted on" with the
   reason. She unticks one part and clicks **Apply**. That is version 1. The next batch starts with the rewritten example.

### What the server calls
```python
studio = open_studio(Path("~/evalstudio"), reviewer="dana", model_cmd="python scripts/codex_ask.py")   # None: model features say why they are off
proj = studio.project(studio.create(NewProject(sentence="...")).id)        # makes the folder. No model call
proj.add_file(Upload(role="material", name="cba-summary.md", text=text))
proj.start(JobRequest(id=uuid4().hex, kind="plan"))                        # returns at once. A thread runs the ask
view = proj.view()                                                         # GET /p/{id}/api/studio, polled: view.job.say, view.plan
proj.set_plan(view.plan.model_copy(update={"count": 40}))
proj.start(JobRequest(id=uuid4().hex, kind="generate"))
proj.offer(Offer(job=proj.view().job.id))                                  # first set: installs revision 0. No change to confirm
wb = proj.workbench                                                        # the engine, unchanged. Version 0
wb.commit(Change(id=uuid4().hex, base=wb.seq, judgements=(Judgement(item=key, decision="out", text="Wrong. The second apron ..."),)))
wb.commit(Change(id=uuid4().hex, base=wb.seq, requests=(Request(id=uuid4().hex, kind="note", text="Stats questions must ..."),)))
proj.start(JobRequest(id=uuid4().hex, kind="revise"))                      # reads the notes after the last revision
view = proj.offer(Offer(job=proj.view().job.id))                           # builds the revision against the state as it is now
wb = proj.workbench                                                        # reopened: fetch it again after every offer
wb.preview(view.proposal.change)                                           # Change(rebase=<fingerprint>, add_rules=<lessons>)
wb.commit(view.proposal.change)                                            # version 1, or Refused with ways out
```

### What to type for the NBA test
> I want to test whether an assistant can answer questions about NBA rules and the salary cap the way a league-office expert would. Each example is
> one question a front-office analyst or a serious fan would ask, with a short correct answer and the two or three facts a correct answer must state.
> Cover the on-court rules (fouls, violations, replay, timing), the collective bargaining agreement (cap, luxury tax, aprons, trades, contracts) and
> rule changes in league history. Use the rules as of the 2023 agreement. Mix easy, medium and hard. No trivia about single games.

Then give three notes, one per lesson path. Leave out an easy card and say "too easy" (the code ladder offers a rule). Leave out a card with a wrong
fact and say what is right (a fix). In the box for the whole set type "Stats questions must name the season" (a new check).

## Shape
### Five invariants
- **F and B, unchanged.** The studio makes two things: a run folder and a `Change` that the page sends to `POST /api/commit`. Both reach the dataset
  only through `core.step`, which is not edited. A test asserts that `studio/` never calls `commit`.
- **C, carry.** Every item that has a judgement is in every later pool, byte for byte, apart from added check facets. An item's key is the hash of its
  text, so a judgement can only apply to the text the expert saw. `sheet.revise` builds each revision this way, and `Project.offer` refuses to install
  a revision when `sheet.broken_carry` is not empty. Generation never makes an orphan.
- **L, lessons hold.** After a revision is applied, no unjudged item that matches a lesson is in the set, for every lesson accepted earlier and not
  retired. A lesson is an engine `Rule`, and `core.decide` reads the rules for every item of every pool. That is the enforcement. The model is told
  the lessons to save calls, and the fake model in the tests ignores them on purpose.
- **N, notes accounted.** Every note since the last revision appears in exactly one proposal part or in "Not acted on" with a reason. The `check` of
  `studio.read` refuses a reply that drops a note.
- **K, bounded brief.** What the model is told is `sheet.brief(plan, rules)`: at most 12 lessons (`MAX_RULES`, counting waiting ones), 6 checks, 3
  tags of 8 values, and 4,000 characters. It is derived on every job and stored nowhere, so it cannot drift. The Policy screen prints it.

### Example shape (Q1)
One example is two items. Their id is `x-` plus 12 hex of the sha256 over input, answer and points.

| Part | Where it lives | What the expert can do |
|---|---|---|
| Input | `case:x-…`. `Case.attrs["input"]`, shown as `view.input`. `family_id` links a rewrite to its original | Keep or leave out the example |
| Reference answer and grading points | `claim:x-…/a`, a `Written` claim. Shown in `view.texts` | Keep, leave out, type a note. A model rewrite is a new example |
| Tags | Editable facets of the answer item, and flat extra fields of `Written` | Correct with a dropdown (`Judgement.edits`). Rules can set them |
| Checks | Yes or no facets of the answer item | Pick as a reason chip. Rules use them |
| A candidate a code check left out | The same two items. The answer is `mined="out"` with the reason, `can_include=True` | **Keep** on the answer puts it in at once |
| Derived facets | `origin`, `born`, `answer check`, number of grading points | Filter, cite |

Tags sit on the answer because `core._validate_edits` allows edits on claim items only. One answer per example makes "leave out the answer" mean
"leave out the example" (the case becomes `empty`). No item is a draft and nothing waits for a re-mine.

### Entry into the engine (Q2)
A second pool builder, `sheet.to_pool`, writes what the session already loads. `open_workbench` hashes three run files and then reads
`workbench/pool.<fingerprint>.json`. It calls the miner's `build_pool` only when that snapshot is missing. A studio project is a run folder with those
three files and the snapshot, so the engine cannot tell it from a mined run.

| File | Changed lines | Added lines |
|---|---|---|
| `workbench/core.py`, `model.py`, `pool.py` | 0 | 0 |
| `workbench/session.py` | 0 | 3: `Workbench.history()`, which the first sketch listed and the build left out. The studio reads the notes through it |
| `workbench/server.py` | 1: `make_server(workbench, port, handle=handle)` | 0 |
| `cases.py` | 1: the `Claim` union | 5: `Written` |
| `spec.py` | 1: the `Label` union | 3: `WrittenLabel` |
| `exporters/__init__.py`, `cli.py` | 0 | 1 registry entry, about 15 for `evalminer studio` |
| `tests/` | 0 | new files under `tests/studio/` |

Coupling kept: `Item.case` is a real `Case`, `core.admitted` returns `Admitted`, export goes through `make_exporter(spec.export)`, and `Pool.spec` is
a real `WorkflowSpec` with `source.kind = "studio"` and a `written` label. Its `evidence` and `cut` hold fixed values that nothing reads. That is the
one place the studio pretends to be a miner. Coupling not used: `build_pool`, sources, mining, gates and `spec.next.yaml`. A scratch run on the real
engine measured this path, with only the `Claim` union widened in memory and `build_pool` patched to raise. A judgement gave the ladder "Leave out
every answer where difficulty is easy". One `Change` rebased onto a pool with a new check and a rule on it. The old rule left out a new easy example
and the export held the corrected tag. The run also found that `core._fulfilled` reads `claim.cites`, so `Written` has that field.

### Onboarding (Q3)
One screen with three steps. Step 1: the sentence, an eval set, material. Step 2: the plan, always shown and editable before any example is written,
because a wrong tag costs a whole generation. **Draft a plan** asks the model. **Write the plan myself** opens the same form empty. Step 3: progress
with counts, then **Open the set**. An error shows on its step with **Run again**.

- **Import.** `.csv`, `.json` (an array of objects) and `.jsonl`. Code guesses each column's role from its name: input (`input`, `question`,
  `prompt`), answer (`answer`, `reference`, `expected`, `output`), points (`points`, `rubric`, `criteria`), title. Any other column with at most 12
  short values becomes a tag. The page shows the mapping with three sample rows and the expert can change a role. Caps: 5 MB, 2,000 rows, 20,000
  characters per cell. A row with no answer and no points is listed as left out.
- **Material.** `.txt`, `.md`, `.csv`, `.json` or pasted text, 1 MB in total. No PDF in this build. The page reads the file and posts JSON, so the
  server stays JSON-only. Code splits it into passages of about 1,200 characters and picks, for each ask, the passages that share the most words with
  the slot's tags and the task, up to 12,000 characters. A written example names its passages, and the card shows them as its evidence thread.
- **No model.** The app opens. The expert imports a set, sets the tags by hand and reviews with the code-only loop. `start` for `plan`, `generate` and
  `revise` answers 409 with "The app was started without a model command. Importing, reviewing and exporting work." Adding a file later is an `import`
  job, which makes a revision with no model.

### Generation (Q4)
| Purpose | The model gets | Reply (closed schema) | Code checks in `Ask.check` |
|---|---|---|---|
| `studio.plan` | The sentence, the start of each material, 10 imported rows | Task, styles, at most 3 tags of 2 to 8 values | Caps, short unique names, no reserved facet name |
| `studio.write` | The brief, 8 slots with tags set by code, 3 kept and 3 left-out examples with their notes, passages, titles to avoid | Per slot: title, input, answer, points, passages used | Every slot once, caps, passages exist, no input equal or near to another in the reply or the set |
| `studio.rewrite` | The brief, one example, the note, passages | One example | Caps, differs from the original, not near another |
| `studio.verify` | At most 20 examples with their passages | Per id: supported, reason (`cases.VerifyReply`) | Every id once |
| `workbench.tag` | One check question, at most 25 examples | Per id: yes or no | Every id once. The example the check came from gets the value the expert's judgement implies |
| `studio.read` | See Q5 | Fixes, lessons, growth, notes not acted on | Every note once. Items, facets and values exist. At most 3 lessons |

Tags are not in a reply. `sheet.allocate` gives each slot its tags so that every value of every tag gets the same count, give or take one. Coverage is
then counted from the pool, and the `cover` lane already steers review to values nobody judged. Duplicates: an equal text is an equal id, and
`sheet.near` (word-set overlap of 0.8 or more) marks the later candidate as left out. Every reference answer gets a second ask, `studio.verify`. A
disputed answer is left out with the reason and shows in the left-out lane, where one click keeps it. A candidate whose check has no answer is left
out as "not checked". Calls run 4 at a time, each on its own `Oracle` over one shared reply cache. Time: one call for 6 examples took 14.6 s
(measured). A batch of 8 with its answer check is about 35 s (estimate). 40 examples take about 70 s if 4 calls do not slow each other, which is not
measured, and about 3 min one at a time. Each example keeps its origin, the revision it was born in, its family, the ask key that wrote it (the
request and reply are in the cache), its passages, and for a rewrite the example it replaces and the seq of the note.

### Reading notes (Q5)
The model runs when the expert clicks **Propose next version**, never by itself. It sees the notes with a seq above `read_through` (at most 40), each
with its example and decision. It also sees the plan, the brief, the facets and the count per tag value. It may propose four kinds of part:

- **fix.** Rewrite one example the expert left out with a note. The old one stays out as judged. The model never rewrites a kept example.
- **lesson.** Up to 3 terms over facets, with leave out or set a tag. A lesson about meaning adds a yes or no question. The job runs `workbench.tag`
  on every example, judged ones too, so the expert's own judgements test the rule. `step` refuses it as `born_contested` when they disagree.
- **new.** More examples for a tag value, or a new value. The model cannot remove a tag value.
- **plan.** A change to the task or style lines.

Each part becomes part of one `Change(rebase=<new pool>, add_rules=<accepted lessons>)`. `Project.offer` builds it, and the page shows the parts with
the notes they came from, the old and new text of each fix, and the engine's `Diff` for the whole change: flips, counts before and after, "Kept as you
judged", and any refusal with its ways out. The code-built ladder stays and still appears at once under a judgement. A model lesson that an active
rule already covers is dropped by `step` as `no_effect` and listed as "Already a lesson". Both kinds are the same `Rule` on the same Policy screen.

### Revisions (Q6)
`sheet.revise(prev, judged, draft, accept)` gives the rows of the next revision: every judged row unchanged, the unjudged rows that no accepted fix
replaces, then the accepted new rows. `offer` runs it against the state at that moment, so a judgement made while the job ran is honoured. The job
worked on a frozen copy and the merge happens in this one pure function. Judgements carry by key. A rewritten example has a new key and no judgement.
`core.step` puts every new item in `state.audit`, so the next batches show new and rewritten examples first, then the items a new lesson moved. A
judgement between offer and apply makes the change `stale`, and the page asks for the offer again.

### Lessons (Q7)
A lesson is an engine `Rule`, with `because` set to the expert's note, word for word. The bound, merging, "implied by another rule", the exception
limit and disputes are invariant B as it is. The Policy screen shows each one with its note, the version it came from, its confirms and exceptions,
and **Retire**. Invariant B refuses a rule that changes no unjudged item or matches one item. Such a lesson waits in `Plan.waiting`. At every later
offer, code adds each waiting lesson that the new pool gives a match to the `Change`, as a locked part. The expert can drop it only by retiring it. A
check lives in `Plan.checks` while a rule or a waiting lesson uses it. The builder raises `Incomplete` for a row with no answer to a check in use.
`Plan.guidance` is advice in the prompt and no more. Only a lesson is a gate.

### Jobs (Q8)
A job is one thread. It writes only under `studio/jobs/<id>/` and never holds a `Workbench`, so `Workbench.commit` on a request thread stays the only
writer of the log. `start` freezes the input (`job.json`) and returns. The job's one result is `draft.json`, written with one rename. The state is
derived from files: a live thread is `running`, `draft.json` is `ready`, `error.json` is `failed`, neither is `interrupted`, a draft whose revision is
in the log is `used`. No stored flag can be wrong after a crash. Starting the same id again runs it from the saved input, and the reply cache returns
every finished ask, so only the missing calls run. A failed batch does not fail the job. It reports "32 of 40 written. One batch failed: the command
exited 1". One job runs per project. Progress is an immutable `JobView` that the thread replaces, so a reader never sees half of one. `offer` is the
only step that writes run files. It writes `studio/rev/<n>/` with one rename, then copies its three files to the project root. That copy is
idempotent, and start-up finishes a copy that a crash cut short before it opens the workbench.

### Projects (Q9)
```
~/evalstudio/                      --home. One process: .lock
  cache/llm/<ask key>.json         replies, shared by all projects
  links.json                       mined runs, listed by path and opened in place
  projects/<slug>/                 a run folder
    spec.lock.yaml                 the topic as a WorkflowSpec: name, the sentence, source studio, label written, export examples
    episodes.json                  ids, the plan, the job, the accepted parts, read_through, the parent fingerprint
    ledger.jsonl                   one Example per line, in or left out with the reason
    workbench/                     the engine's: log.jsonl, pool.<fingerprint>.json, exports/, handoff/
    studio/topic.json, files/, rev/0000/ ..., jobs/<id>/job.json, draft.json, llm/
```

`evalminer studio [--home DIR] [--port 8765] [--reviewer NAME] [--model-cmd CMD]`. The model command is the one model option. The home page lists
every project with its kind, version, size, trust and job state. A mined run is added by path and opens with the same `open_workbench`. Its model
buttons are off: "This set comes from the miner." `evalminer serve --run-dir` works as before.

### Export (Q10)
Unchanged path: `Change(export=True)`, then `make_exporter(PluginRef(kind="examples"))`. The new exporter writes `examples.jsonl` (`id`, `input`,
`reference_answer`, `grading_points`, `tags` with corrections applied, `origin`, `revision`), `examples.csv` for a spreadsheet, and `dataset.json`
with the counts per tag value and the digest. `render_input` returns `case.attrs["input"]`.

### Screens, API and module map (Q11)
- **Home** (new): the project list and **New eval set**. **Onboarding** (new): Q3.
- **Review**: a model chip with the job's progress, a text box for the whole set (a `Request` note), **Propose next version**, and the proposal panel,
  which replaces the rebase banner. Words: "answer", "Left out by a check", "New since your last version". The card needs no new part.
- **Dataset**: a count per tag value, and **Add examples** (a file, or n more from the model).
- **Policy**: the rules as today, the waiting lessons with **Retire**, and "What the model is told" (the brief with its size). With the
  stream it also lists "The model remembers": the preferences of STREAM.md, each with the instruction it came from and **Remove**.

| Method and path | Body | Response |
|---|---|---|
| GET `/`, GET `/p/{id}/` | | `studio.html`, `index.html` |
| GET `/api/home` | | `Home` |
| POST `/api/projects` | `NewProject` | `ProjectCard` |
| GET `/p/{id}/api/studio` | | `StudioView`. The page polls it every 2 s while a job runs |
| POST `/p/{id}/api/studio/files` | `Upload` | `StudioView`, or 422 `{say}` for a file over a cap |
| POST `/p/{id}/api/studio/plan` | `Plan` | `StudioView` |
| POST `/p/{id}/api/studio/jobs` | `JobRequest` | 202 `StudioView`, or 409 `{say}` when a job runs or no model is connected |
| POST `/p/{id}/api/studio/jobs/{job}/cancel` | | `StudioView` |
| POST `/p/{id}/api/studio/proposal` | `Offer` | `StudioView` with `proposal.change` and `proposal.diff` |
| every existing route, under `/p/{id}` | as today | as today, answered by `workbench.server.handle` |

```
src/evalminer/
  cases.py, spec.py, cli.py     + Written, WrittenLabel, `evalminer studio`                              backend
  exporters/examples.py         new exporter                                                              backend
  workbench/                    core, model, pool untouched. session + history(). server: one line        backend
    static/                     app.js: API base from the address, studio panel. studio.html, studio.js   page
  studio/
    model.py                    the contract. Written first by both builders, then frozen                 both
    sheet.py                    pure: Example, ids, allocate, near, revise, to_pool, broken_carry, brief  backend
    asks.py                     pure: the six asks, each a prompt, a closed reply model and a check       backend
    jobs.py                     threads, parallel Oracle calls, progress, draft.json, restart             backend
    store.py                    disk: home, files, import parsing, revisions, install                     backend
    project.py                  open_studio, Studio, Project. All the server imports                      backend
    server.py                   the routes above                                                          backend
tests/studio/                   fake_model.py, mock_studio.py (both, day one), test_*.py                  backend
```

The split: both builders write `studio/model.py` and the route table first. `mock_studio.py` then serves every route from those types with a scripted
job and a canned proposal, as `tests/workbench/mock_api.py` does for the engine, so the page builder never waits. Interface depth: the server sees 4
methods on `Studio` and 6 on `Project`. Behind them are parsing, column mapping, slot allocation, prompts, passage choice, parallel calls, retries,
reply checks, duplicates, check columns, note reading, carry, revisions, install and restart. The page gets one read model, `StudioView`.

### Type sketch
```python
# cases.py. One changed line: Claim = Annotated[Finding | Verdict | Written, Field(discriminator="kind")]
class Written(BaseModel):                    # a reference answer that a model or a person wrote. Only the expert's judgement backs it
    model_config = ConfigDict(frozen=True, extra="allow")
    __pydantic_extra__: dict[str, str] = Field(init=False)   # the topic's tags, flat, so core.admitted applies a correction as today
    kind: Literal["answer"] = "answer"; id: str; text: str; points: tuple[str, ...] = ()   # kind is the noun in rule sentences
    cites: tuple[str, ...] = ()              # always empty. The engine's rebase reads it on every claim
# spec.py. One changed line: Label = Annotated[FindingsLabel | VerdictLabel | WrittenLabel, Field(discriminator="shape")]
class WrittenLabel(Frozen):
    shape: Literal["written"]; channel: str = "studio"; tags: dict[str, tuple[str, ...]]
    def choices(self) -> dict[str, tuple[str, ...]]: return self.tags

# studio/model.py. The wire contract. Wire JSON is model_dump(mode="json"). It imports workbench.model only.
MAX_AXES, MAX_VALUES, MAX_CHECKS, BRIEF_CHARS, BATCH, PARALLEL, NEAR = 3, 8, 6, 4000, 8, 4, 0.8
JobKind = Literal["plan", "generate", "revise", "import"]
JobState = Literal["running", "ready", "failed", "interrupted", "cancelled", "used"]
ColumnRole = Literal["input", "answer", "points", "title", "tag", "ignore"]
class ModelInfo(Frozen): connected: bool; label: str = ""; why_not: str = ""
class NoteRef(Frozen):                       # the expert's words and where they said them. item is None for a note about the whole set
    seq: int; on_version: int; text: str; item: ItemKey | None = None; title: str = ""
class Unread(Frozen): note: NoteRef; why: str
class Axis(Frozen): name: str; values: tuple[str, ...] = Field(min_length=2, max_length=MAX_VALUES)
class Check(Frozen):                         # a yes or no question that a model answers for every example. A facet that rules can use
    name: str; question: str; bad: Literal["yes", "no"]; born: int; note: NoteRef | None = None
class Lesson(Frozen):                        # a rule the engine would refuse today because it changes nothing yet. It waits for its first match
    rule: Rule; note: NoteRef; born: int
class Plan(Frozen):
    task: str; input_style: str = ""; answer_style: str = ""; guidance: str = ""       # at most 600 characters each
    axes: tuple[Axis, ...] = Field(default=(), max_length=MAX_AXES); checks: tuple[Check, ...] = Field(default=(), max_length=MAX_CHECKS)
    waiting: tuple[Lesson, ...] = (); count: int = Field(default=40, ge=1, le=400)     # active rules plus waiting <= MAX_RULES, checked at offer
class NewProject(Frozen): sentence: str = ""; name: str = ""; run_dir: str | None = None     # run_dir lists a mined run
class Upload(Frozen): role: Literal["set", "material"]; name: str; text: str; mapping: dict[str, ColumnRole] = {}
class ColumnView(Frozen): name: str; role: ColumnRole; sample: tuple[str, ...]
class FileView(Frozen):
    id: str; role: Literal["set", "material"]; name: str; chars: int; rows: int = 0; columns: tuple[ColumnView, ...] = (); problems: tuple[str, ...] = ()
class JobRequest(Frozen): id: str; kind: JobKind     # the page picks the id. The same id is the same job
class Step(Frozen): say: str; done: int; of: int
class JobView(Frozen):
    id: str; kind: JobKind; state: JobState; say: str; steps: tuple[Step, ...] = (); started: datetime; finished: datetime | None = None
    written: int = 0; left_out: int = 0; failed_asks: int = 0; error: str = ""         # error: one sentence, and what to do next
class Proposed(Frozen):                      # one part of a proposal. The expert can untick it unless it is locked
    id: str; kind: Literal["lesson", "fix", "new", "plan"]; say: str; notes: tuple[NoteRef, ...] = ()
    rule: Rule | None = None; before: ItemKey | None = None; after: tuple[ItemKey, ...] = ()
    locked: bool = False; problem: str = ""  # locked: a waiting lesson that now has a match. problem: the engine's refusal, in its words
class Offer(Frozen): job: str; parts: tuple[str, ...] | None = None     # None accepts every part. () discards the proposal
class ProposalView(Frozen):
    job: str; parts: tuple[Proposed, ...]; accepted: tuple[str, ...]; unread: tuple[Unread, ...] = ()
    change: Change; diff: Diff               # change: what the page sends to POST /api/commit. diff: the engine's preview of it
class BriefLine(Frozen): say: str; source: str; note: NoteRef | None = None   # source: plan | rule:<id> | waiting | check:<name>
class ProjectCard(Frozen):
    id: str; name: str; sentence: str; kind: Literal["studio", "mined"]; stage: Literal["setup", "open"]
    version: int = 0; examples: int = 0; trust: float = 0.0; job: JobState | None = None
class Home(Frozen): model: ModelInfo; projects: tuple[ProjectCard, ...]
class StudioView(Frozen):                    # everything the studio parts of the page show. Every studio route returns it
    project: ProjectCard; model: ModelInfo; files: tuple[FileView, ...] = (); plan: Plan | None = None
    job: JobView | None = None; proposal: ProposalView | None = None; notes_unread: int = 0
    brief: tuple[BriefLine, ...] = ()        # what the next job tells the model, line by line

# studio/sheet.py. Pure. No I/O, no clock, no model.
class Example(Frozen):                       # one line of a revision's ledger.jsonl. Its id is its text
    id: str; title: str; input: str; answer: str; points: tuple[str, ...] = (); tags: dict[str, str] = {}; checks: dict[str, str] = {}
    status: Literal["in", "out"] = "in"; why: str = ""; detail: str = ""   # why: near-duplicate | answer check disagreed | not checked
    origin: Literal["imported", "generated", "rewritten"]; born: int; family: str; at: datetime
    replaces: str | None = None; note: int | None = None; ask: str | None = None; sources: tuple[str, ...] = ()
class Slot(Frozen): n: int; tags: dict[str, str]
class Draft(Frozen):                         # what one job made: jobs/<id>/draft.json. It is not a pool and not a change
    job: str; kind: JobKind; read_through: int; plan: Plan; rows: tuple[Example, ...] = (); parts: tuple[Proposed, ...] = (); unread: tuple[Unread, ...] = ()
    checks: dict[str, dict[str, str]] = {}   # check name -> example id -> yes | no, for every example of the set
class Incomplete(Exception): """A row has no answer to a check that a lesson names."""
def example_id(input: str, answer: str, points: Sequence[str]) -> str: raise NotImplementedError
def allocate(plan: Plan, have: Mapping[tuple[str, str], int], n: int) -> list[Slot]: raise NotImplementedError   # n slots that level every tag value
def near(a: str, b: str) -> bool: raise NotImplementedError          # the word sets of two inputs overlap by NEAR or more
def revise(prev: Sequence[Example], judged: Collection[str], draft: Draft, accept: Collection[str]) -> tuple[Example, ...]:
    """The rows of the next revision. Enforces invariant C. Raises Incomplete."""
    # TODO: copy every judged row as it is, adding new check answers only. Keep the unjudged rows no accepted fix replaces.
    # TODO: add the accepted new rows. Mark a row equal or near to a kept row as out. Drop a rewrite of a row the expert kept.
    raise NotImplementedError
def to_pool(spec: WorkflowSpec, rows: Sequence[Example], fingerprint: str) -> Pool:
    """Two items per row, and the facets. `problems` is always empty, so the session never calls build_pool."""; raise NotImplementedError
def broken_carry(old: Pool, new: Pool, judged: Collection[ItemKey]) -> list[ItemKey]:
    """Judged keys that are missing or differ in the new pool, apart from added check facets. Must be empty."""; raise NotImplementedError
def brief(plan: Plan, rules: Sequence[RuleView]) -> tuple[BriefLine, ...]: raise NotImplementedError   # plan, rule, waiting and check lines. Raises over BRIEF_CHARS

# studio/asks.py. Pure. Each returns llm.Ask values. Every reply model is closed: no open maps, every field required.
def plan_ask(sentence: str, files: Sequence[FileView], excerpts: Sequence[str]) -> Ask: raise NotImplementedError
def write_asks(plan: Plan, brief: Sequence[BriefLine], slots: Sequence[Slot], shown: Sequence[Example],
               passages: Mapping[str, str], avoid: Sequence[str]) -> list[Ask]: raise NotImplementedError
def rewrite_ask(plan: Plan, brief: Sequence[BriefLine], row: Example, note: NoteRef, passages: Mapping[str, str]) -> Ask: raise NotImplementedError
def verify_asks(rows: Sequence[Example], passages: Mapping[str, str]) -> list[Ask]: raise NotImplementedError
def tag_asks(check: Check, rows: Sequence[Example], origin: str | None) -> list[Ask]: raise NotImplementedError
def read_ask(notes: Sequence[NoteRef], rows: Mapping[ItemKey, Example], plan: Plan, brief: Sequence[BriefLine],
             facets: Sequence[Facet]) -> Ask: raise NotImplementedError

# studio/project.py. The server imports this module and studio.model, and nothing else of the studio.
def open_studio(home: Path, reviewer: str, model_cmd: str | None = None) -> Studio:
    """Take <home>/.lock. Finish a revision copy that a crash cut short. A job with no draft and no error is interrupted."""; raise NotImplementedError
class Studio:
    def home(self) -> Home: raise NotImplementedError
    def create(self, new: NewProject) -> ProjectCard: raise NotImplementedError
    def project(self, id: str) -> Project: raise NotImplementedError
    def close(self) -> None: raise NotImplementedError
class Project:
    @property
    def workbench(self) -> Workbench | None:
        """The engine, unchanged. None until the first set exists. A new object after every offer, so never keep it."""; raise NotImplementedError
    def view(self) -> StudioView: raise NotImplementedError
    def add_file(self, upload: Upload) -> StudioView: raise NotImplementedError     # cap, parse, guess roles. A set sent again with a mapping replaces the file
    def set_plan(self, plan: Plan) -> StudioView: raise NotImplementedError
    def start(self, request: JobRequest) -> StudioView: raise NotImplementedError   # freezes the input and returns. Raises Busy or NoModel
    def cancel(self, job: str) -> StudioView: raise NotImplementedError
    def offer(self, offer: Offer) -> StudioView:
        """Turn a draft into a revision against the state as it is now, install it, reopen the workbench, preview the change.
        The only method that writes run files. No model call. The same offer twice gives the same change id."""; raise NotImplementedError

# studio/jobs.py and studio/store.py. Internal to the studio.
class Given(Frozen):                         # a job's frozen input: jobs/<id>/job.json. The thread reads nothing else
    plan: Plan; rows: tuple[Example, ...]; judged: tuple[str, ...]; notes: tuple[NoteRef, ...]; rules: tuple[RuleView, ...]
    facets: tuple[Facet, ...]; passages: dict[str, str]; read_through: int
class Jobs:                                  # runs asks on threads. Writes only under studio/jobs/. Never holds a Workbench
    def start(self, id: str, kind: JobKind, given: Given) -> JobView: raise NotImplementedError
    def view(self, id: str | None = None) -> JobView | None: raise NotImplementedError      # None: the newest job. cancel(id) has the same shape
    def draft(self, id: str) -> Draft: raise NotImplementedError
def install(project: Path) -> str: raise NotImplementedError     # root files := newest revision not discarded. Idempotent. Returns the fingerprint
```

### Tests (Q12)
`tests/studio/fake_model.py` is the model command. It reads the request JSON, switches on `purpose`, and builds its reply from the plain blocks the
prompts carry (`SLOT 3`, `EXAMPLE x-…`, `NOTE 41`, `CHECK name`). It uses no clock and no randomness. A note that starts with `fix:`, `lesson:`,
`check:` or `more:` gets that kind of part, and any other note is not acted on. The tagger answers the bad value when the text holds `[breaks
<check>]`. Modes: `plain`. `stubborn` writes every example in the first value of each tag and with every `[breaks …]` mark, so it ignores all lessons.
`sloppy` gives a wrong reply on attempt 0. `broken` exits 1. `--sleep MS` and `--log FILE` record each call with its start and end. The tests use an
invented topic.

1. **Engine untouched.** A studio project opens with `open_workbench` while `build_pool` is patched to raise. The 301 tests run as they are.
   `workbench/` imports nothing from `studio/`, and `studio/server.py` imports only `project` and `model`.
2. **C.** Random judgements, then random drafts that rewrite, drop and re-tag judged rows. After `offer`, `broken_carry` is empty, `diff.orphans` is
   empty, and `decide` on every judged item is as before.
3. **L.** With `stubborn`: apply a tag lesson and a check lesson at version N, then generate twice. At every later version `browse(decision="in",
   where=rule.when)` has no unjudged row. A waiting lesson enters the first `Change` whose pool matches it, and `offer` cannot leave it out. With
   `broken` for `workbench.tag`, the new candidates are left out as "not checked".
4. **K.** After 200 random notes and proposals: at most 12 rules and waiting lessons, 6 checks, 4,000 characters. The prompt the fake logged holds
   exactly the lines of `StudioView.brief`. A retired rule is gone from the next prompt and its check from the next pool.
5. **N, and the model writes no decision.** Every note above `read_through` is in one part or in `unread`. A reply that drops a note is rejected and
   asked again. After a job in any end state, `log.jsonl` has the same bytes as before `start`. No file under `studio/` contains `.commit(`.
6. **Jobs.** With `--sleep 2000`: `start` and `GET /api/studio` answer in under 100 ms, a judgement commits during the job, and the log shows two
   calls that overlap. A second job gets 409. Drop the `Studio` in the middle of a job and open the home again: the project opens at the same version
   and the job is `interrupted`. Start it again: the log shows only the missing calls, and the draft equals the draft of an uninterrupted run.
7. **Install.** Fail the copy after each of its writes in turn. Each reopen ends on the same fingerprint and the workbench opens.
8. **Untrusted input.** A file over a cap gets 422 with a sentence. A reply with a 1 MB string, an unknown slot, id or facet, or markup is rejected or
   shown as text, and nothing from a rejected reply is in the pool.
9. **No model.** Create, import 12 rows, set the tags, open, judge, apply a ladder rule, export. `generate` gets 409 with the reason. `Oracle` is
   never built and no request file exists under the home.
10. **Contract and export.** Every answer of `handle()` and of `mock_studio.py` validates against its model type. Engine routes under `/p/{id}` equal
    `workbench.server.handle`. The export has one line per example in the set, tag corrections applied, and stable bytes.

The real-model drive on the NBA topic must show: a plan in under 30 s. 40 examples with the measured time for 1 and for 4 parallel calls. Three notes
of the three kinds turned into a ladder rule, a fix shown beside the old text, and a check lesson. After two more generations, no example in the set
breaks a lesson, the fixed fact stays fixed, and the ten judgements are as made. The Policy screen shows each lesson with its note, and a retired
lesson is gone from "What the model is told". Kill the server in the middle of a generation. The project opens at the same version and the rerun is
faster. With no model command the page says so and the code-only loop works. Record the share of disputed answers the expert agrees are wrong.


## Tradeoffs accepted
- We accept one answer item per example, with the grading points inside it and no button per point, in exchange for a mapping that needs no engine
  change and where leaving out the answer leaves out the example.
- We accept that a rewrite is a new example and the old one stays a card, in exchange for judgements that only apply to text the expert saw.
- We accept miner file names and two unread spec fields, in exchange for zero changed core lines and a project the plain workbench opens.
- We accept that a check is a model's yes or no reading, in exchange for lessons about meaning. The decision stays a rule in code, the check must
  agree with the judgement it came from, and the audit lane samples what the rule moved.
- We accept a waiting list for lessons that change nothing yet, in exchange for keeping invariant B as it is.
- We accept that the model runs only on a click, one job per project, in exchange for cost the expert controls and no surprise.
- We accept a log replay on each offer and text-only material, in exchange for no new method on `Workbench` and a JSON-only server.

## Alternatives considered
- **A pool that does not know the miner** (a payload protocol in `model.py`). The types are cleaner, but it edits `model.py` and `core.py` in about
  ten places and every test that builds an `Item`, and each engine reader then has to know two pool kinds. The interface gets wider and hides nothing.
- **The studio as a source plugin**, with made-up episodes and events so that the miner's `build_pool` builds the pool. No new builder, but
  `build_pool` derives the facets itself, so there is no place for tags or checks, and the evidence threads are fake.
- **Lessons as a growing instruction file that a model condenses.** The smallest interface. Enforcement is prompt wording, a condense step can drop a
  lesson, and the expert cannot preview what a changed sentence does to the set.
- **Examples edited in place under stable ids.** Lineage is simpler, but a kept example can then ship text the expert never saw.
- **Jobs in a worker process with a queue.** A model call survives a server crash, but it adds a second process, a second lock and a protocol. The
  reply cache already makes a rerun cost only the calls that did not finish.

## Implementation reconciliation
- `src/evalminer/studio/model.py` is written (the orchestrator, before the build). It differs from the sketch in four places. `NewProject` has no
  `run_dir` and `ProjectCard` has no `kind` (amendment 1). `JobRequest.count` says how many more examples a later `generate` job writes.
  `ExampleView` carries an example's text, and `Proposed.before` and `Proposed.after` hold `ExampleView`s instead of keys, because the new pool is
  not the open pool and the page cannot fetch its cards. `Proposed.check` carries the question of a lesson about meaning.
- `src/evalminer/models/codex_cli.py` is written and was run against the real CLI (the orchestrator).
- The backend is written (the backend owner). `studio/model.py` got no new field. The bullets below are every departure from this design.
- **Engine files.** `workbench/core.py`, `model.py` and `pool.py` have no changed line. The small edits are `cases.Written`, `spec.WrittenLabel`,
  one line in `exporters/__init__.py`, `Workbench.history()`, the `handle=` parameter of `workbench.server.make_server`, the `studio` command in
  `cli.py`, and two opt-in arguments of `llm.Oracle` (`max_output`, `stop`). With either argument set, the command runs in its own process group
  with files in place of pipes, and it is killed at the time limit, over the reply size, or when the job stops. The retry loop also ends when the
  job stops. Callers that pass neither argument run the old code path.
- **An empty log has no proposal.** The engine starts an empty log on the newest run files. So an offer made after the set is open, before the
  expert committed anything, installs the revision at once and returns `proposal None`, as the first set does.
- **One proposal at a time.** While a proposal waits, a new job and `POST /api/studio/plan` answer 409 "A proposed version waits for you. Apply
  it or discard it first." The mock forgets the waiting proposal instead.
- **Offer is idempotent.** An offer for a job whose draft the log already holds changes nothing and returns the view. `Offer(parts=())` drops
  the waiting revision of that job, and the job then reads `cancelled` with "Discarded. Nothing was changed." The same job id started again
  makes the draft again from cached replies. A `plan` job stays `ready` and is never `used`.
- **Each part is tried against the engine.** The offer tries the lessons one by one with `core.preview` on the new pool. A lesson that the
  engine refuses as `no_effect` goes to `Plan.waiting`, ticked or not, because its note counts as read. It carries a `problem`, it is not in
  `accepted`, and the expert drops it by retiring it through the plan route. Any other refusal is shown as the part's `problem` in the
  engine's words. Three more problems come from the studio: "Already a lesson.", the bound of 6 checks, and the bound of 12 lessons active or
  waiting. A fix for an example that the expert kept after the note carries "You kept this example after the note, so it stays as it is."
  A waiting lesson that now matches becomes a locked part. A waiting lesson that an active rule covers is dropped.
- **A stale draft answers 409.** A revise draft whose notes a version already holds is refused. So is a draft whose new rows lack an answer to
  a check that came into use after the job ran. Check answers on rows are cut to the checks in use at every offer.
- **N allows one note in several parts.** The real model skipped a whole note that asked for more examples and for a lesson, because the reply
  had to put each note in exactly one list. Now a note is in at least one list, a skipped note is in no other list, and `more` holds no more
  entries than the job has notes. Invariant N reads: every note is in one part or more, or in "Not acted on" with a reason.
- **Reserved names.** A tag or a check cannot be named `kind`, `id`, `text` or `cites`, as well as `origin`, `born`, `answer check`, `points`
  and `mentions`. Tags are stored beside those fields on the written answer. An import column with such a name is not guessed as a tag, and the
  file view says so when the expert maps it to one.
- **Import.** A column becomes a tag only with 2 to 8 short values. A row of a later file that the set already holds is skipped by id, and a
  near-duplicate of a row in the set comes in as left out with that reason. Rows imported after checks exist get check answers from the model,
  or are left out as "not checked" when no model is connected.
- **Jobs.** A `plan` job runs only before the first set. After that, tags and values only grow, and material is only added. One revise job
  reads at most 40 notes, cut at the end of a change, and the rest wait for the next job. Notes are numbered from 1 in the prompt. The read
  reply has `lessons` (facet rules) and `checks` (questions) as two lists. A job folder keeps `job.json`, `draft.json` or `error.json`, and
  the replies a check rejected. The shared reply cache keeps every accepted reply.
- **Brief.** A lesson or check line is cut at 108 characters and the plan's own lines get 2,038 characters, so the brief cannot pass 4,000.
  A lesson sentence in a proposal counts matches on the new pool directly.
- **Internal shapes.** `Example.verified`, `Draft.files`, `Draft.summary` and `Draft.failed_asks` are new. `sheet.revise` takes
  `(prev, judged, draft, accept)`, `sheet.to_pool` takes the passages, and `sheet.allocate` takes `start` and `fixed`. The export adds `title`.
- **HTTP.** Before the first set, engine routes under `/p/<id>` answer 404 "This eval set has no examples yet." Only a request body that does
  not fit its contract type answers 422 with the field. A validation error past that point is a bug and answers 500 from the engine's server.
- **Known gaps.** The writer still fills slots for a tag value that a lesson leaves out, so those examples are written and then left out. Rules
  added in the engine's own ladder can push active plus waiting lessons past 12, and the brief then shows the first 12. A proposal part lists
  an imported near-duplicate under `after` although the engine's diff leaves it out.
- The backend review (`REVIEW-astra-backend.md`) is worked in (the backend fixer). Each bullet below is one behaviour that changed for a
  person or for the page. `studio/model.py` got one field, `NoteRef.nth`. No route was added or removed. Each new refusal is named below.
- **A failed install is finished on the next request.** When the copy of a revision into the workbench fails, every route under `/p/<id>`
  answers 500 "A file could not be read or written. Try again." and the next request tries the copy again. A project with a revision is
  never shown as a project with no examples, and an offer cannot replace a revision that is already installed.
- **The commit route takes a rebase only from the proposal.** `POST /p/<id>/api/commit` with a `rebase` answers 409 `{say}` unless the body
  is the waiting proposal's `change` as it is: "The proposed version comes with its own change. Apply the proposal as it is, or discard
  it." With no proposal it says "There is no proposed version to apply." A change the log already holds still returns its receipt, and a
  change without `rebase` goes to the engine as before.
- **A draft cannot change what a check means.** An offer answers 409 "The check “x” changed after this draft was made, so its answers no
  longer fit. Start a new job." when the draft holds another question for a check of the plan. A check answer the set recorded is never
  replaced.
- **Checks leave a candidate out at the offer, not in the draft.** A draft row has no status from checks. `Example.unanswered` holds the
  sentence that says why a check has no answer. The offer leaves a candidate out as "not checked" only for a check that is in use with the
  chosen parts. A check whose last lesson was retired, or whose lesson the expert unticked, leaves no candidate out.
- **A file is read when its rows come in.** A revision records a set file only when the `import` part is accepted. A file whose part was
  unticked can be imported later.
- **A file is read against the tags of the plan.** A column named like a tag of the plan, in any case, is that tag, with one value too.
  The file view is made again from the stored text, so it follows the plan. `Stored.mapping` holds only the roles the expert chose.
- **Tag values the plan cannot take are refused before anything is installed.** The offer answers 409 "The tag x has a value that is not
  one line of at most 40 characters: “…”. Shorten it, or set that column of the file to ignore." or "These examples would give the tag x 9
  values, and a tag can have at most 8. Leave that part out, or set that column of the file to ignore." The plan lists every value that
  an example carries, and the pool lists only the plan's values and `unset`.
- **A job that runs again has no old draft.** Starting a discarded or failed job again removes its draft first. An offer for it answers
  409 "That job has no finished result to show. Wait for it, or start it again." until the new draft is ready.
- **A waiting lesson holds new candidates out.** A new candidate that matches a waiting lesson comes in as left out. Its reason is the
  lesson's sentence and its detail is "This example matches a lesson that waits for a second match. Keep it if it belongs in the set."
  The part's sentence ends with "A lesson that waits holds N out." The expert keeps it with one click. An example that was already in
  the set is not held out.
- **The studio's own export reads back as it was written.** A file whose rows have exactly the keys of `examples.jsonl` is not guessed:
  `reference_answer` is the answer, `grading_points` the points, and each key under `tags` a tag. A key of a nested object that is also
  a top-level column shows as `<object>.<key>` in the file view. Rows of such a file carry `Example.kept`, and two kept rows are never
  each other's near-duplicate. A tag with one value in the file is still dropped, because `Axis` needs two values.
- **A note has an identity.** `NoteRef.nth` (default 0) is the place of the words in change `seq`: its judgements in order, then its
  requests. `(seq, nth)` names one note, so two notes with the same words in one change are two notes. A note that got a part is never
  under "Not acted on". When a call for such a note failed, the job's sentence ends with "One call to the model failed: …". One note with
  several reasons is one entry.
- **A note on a judgement that was made again is accounted.** It still counts in `notes_unread`. The next revise job lists it under "Not
  acted on" with "You judged this example again after this note, so the note was set aside." and the model does not read it. A revise job
  starts when only such notes wait.
- **One job reads at most 40 notes, whatever the changes hold.** A change that would take the job past 40 waits whole for the next job.
  A change with more than 40 notes is read in parts. `Meta.read_within`, `Draft.read_within` and `Given.read_within` hold the `nth` of
  the last note read in change `read_through`, or None when that change was read whole.
- **An example names a passage once, and at most 4.** A reply that repeats a passage id, or names more than 4, is refused with "… must
  name each passage once, and at most 4 passages", and the model answers again. The prompt is unchanged.
- **The runner.** A command that writes over 1,000,000 bytes to stderr is stopped with "the command wrote over 1000000 bytes to stderr".
  The process group is killed on every exit path. Each write to the reply cache goes through its own temporary file.
- **Still open after the review.** A lesson that matches one example that is already in the set waits, and that example stays in the
  set. `examples.csv` is read by guessed column names, so a tag named `answer` takes the answer's place there.
- The expert drive (`REVIEW-expert-drive.md`, G1 to G6 and the contract line) is worked in (the backend owner, round 2). `studio/model.py`
  got no new field. No route and no status code changed. Each bullet below is one behaviour that changed for a person or for the page.
- **Derived facets have names a person uses (G6).** `Facet.label` is "source" for `origin`, "added in version" for `born` and "grading
  points" for `points`. `answer check` keeps its label. `Facet.name` is unchanged, so stored rules and `f.<name>` queries still work. A
  rule sentence reads "Leave out every answer where grading points is 1". The page's `STUDIO_LABEL` is keyed by the old labels `origin`
  and `born`, so it matches nothing now.
- **`StudioView.notes` is filled (contract).** It holds every unread note, oldest first, and `notes_unread` is its length. `title` is the
  title of the example a note is about, or "" for a note on the whole set. A note on a judgement that was made again is in the list, and
  the job sets it aside. One job reads the first 40.
- **The plan names the set (G3).** The plan reply has `name`, one line of at most 60 characters. A project made without a name takes it
  when the plan is ready, and the home list shows it. The id, the address and the folder stay. `Topic.named` records that the expert
  typed the name, and such a name is never replaced. With no model the first six words of the sentence stay.
- **A note can ask for examples by up to three tags, or by none (G1).** `more` holds `where`, a list of 0 to 3 `{tag, value}`, and
  `count` from 1 to 16. The part reads "3 new examples where Topic is Playoffs and Finals and Difficulty is Hard." or "4 new examples,
  spread over every tag." One job adds at most 40 examples from notes, in note order. A request that is cut ends with "Your note asked
  for 16, and one version adds at most 40 new examples." A request with nothing left is under "Not acted on" with "The notes before this
  one already ask for 40 new examples, the most one version adds. Ask again after this version."
- **A rewrite carries its own tags (G2).** The rewrite reply has `tags`, one value of the plan for every tag, and code refuses any other
  reply. So `after.tags` of a fix can differ from `before.tags`: Difficulty is Easy before and Hard after the note "Too easy."
- **The answer check also checks the tags (G4).** The verify reply lists `misfits`: a tag, the value of the plan that fits or "", and
  why. With a value the example takes it, and its card has the text "tag changed by the answer check", which reads "The answer check
  changed Premise from False to Sound. <why>". With no value the example is left out with the reason "tag does not fit" and the detail
  "The answer check found no value of Premise that fits this example. It was written as False. <why>". The job's sentence adds "The
  answer check changed a tag on 2 examples." Only new rows change.
- **One example per fact (G5).** After writing, the ask `studio.same` groups the new examples that test one fact. One ask reads 40 new
  examples in full and the id and title of at most 200 others, the set's examples among them. All but the first of a group are left out
  with the reason "Tests the same fact as “<title>”" and the detail "<the fact> “<title>” already tests this. Keep this example if the
  set should test it twice." The first is an example the set holds, else the first new one that no other check left out. Each reason
  names a title, so the left-out lane shows one group per example that stays. `Example.same` holds that example's id, and the funnel
  counts every repeat under one key, `same fact`. A job shows a third step, "Looking for repeated facts", and its sentence adds "8
  examples are left out because another example tests the same fact." When the ask fails the job still ends `ready` and says "The check
  for repeated facts failed, so the set may test one fact twice. One call to the model failed: …". The ask runs for the first set, for
  a later `generate` and for the examples a note asks for. Rewrites and imported rows are not compared.
- **Internal shapes of this round.** `Draft.name`, `Example.retagged`, `Example.same` and `Topic.named` are new. `asks.verify_asks`
  takes the plan first. A job writes every batch, then runs the answer checks and `studio.same` side by side, still 4 calls at a time.
- **Known gaps of this round.** When the example that stays for a fact is left out later, by a lesson or as a near-duplicate, its
  repeat stays left out until the expert keeps it. A tag named like a new label, for example `source`, shares that label with the
  derived facet. `studio.same` is the model's judgement: on the same 40 NBA examples two wordings of its prompt left out 8 and then 10.

- **A file can be taken back (the orchestrator, after the page review).** `POST /p/<id>/api/studio/files/<file id>/remove` answers the view.
  It answers 404 "There is no such file in this eval set." for an unknown id and 409 in four cases: a job is running ("The model is reading
  the files now. Stop the job or wait until it ends."), the first set waits to be opened ("The first set is already written with this file.
  Open the set, or start a new eval set without the file."), a proposal waits, or the set is open and the file is material or a set file whose
  rows a version holds ("Examples in the set came from this file, so it stays. Leave those examples out instead."). `StudioView.notes` is new
  in the contract: the unread notes, oldest first.

- Final expert run on the real model (the orchestrator, after both review rounds). Four changes came from it.
  - The engine changed, so "the engine is unchanged" no longer holds. An item the expert kept with a corrected tag is no exception to a rule
    that the corrected tags no longer match. Before, correcting Difficulty from Easy to Medium made the lesson "leave out Easy" disputed and
    blocked export. Invariant B's text in `core.py` names the clause. The reviews below changed how the engine does it.
  - `Project.view` reads the job before it syncs the plan. Read after, a plan job that ended between the two reads showed as ready with no plan
    (a test failed once in about five full runs). The third review tightened this, see below.
  - A lesson refused because it disagrees with kept examples names them: "This lesson disagrees with what you decided on “…”. To use it, discard
    this proposal, judge that again, then propose again." (`project._disagrees`). The engine's sentence only counted them.
  - The contract got two additive fields. `FileView.used` says the open set was made with the file, so the page offers no second import of it.
    `Proposed.waits` marks a lesson that waits, so the page does not compare sentences to tell it from a refused part.
- Third to tenth review (gpt-6.3-astra, on the five changes above, then on each round of fixes). The third found ten defects. The fourth
  found that four of the nine fixes were wrong or incomplete, and it named five more edge cases next to them. The fifth found that the
  redesign could refuse a stored log on replay, made the page print a negative count, and moved a timing window into three writes. The
  sixth found that a kept example that leaves was reported two ways on one screen, that a plan could still land between a write's sync
  and its start, and that a result written late could hide a job that ran again. The seventh was a narrow confirm review. It found five of
  those six items closed and replay unchanged over 328 stored entries. It also found that a kept example that was already out was
  counted as leaving in one sentence, that a draft the disk refused no longer said why, and that an example that returns was counted
  twice (older than this build). The eighth was a narrow confirm review of those fixes. It found that the expanded row of a kept
  example still said the example leaves now, that the seventh-round change to `Jobs.close` let the app let go of the home while a
  result was being written (a regression against the sixth round), and that a second browser tab could run an older job again behind a
  newer one. It also named four tests that passed with their guard removed. The ninth was the confirm review of those fixes. It found
  the lock and the stale-tab fix closed. It found the new row sentence still wrong in three places on the mined-run page: its promise
  fails when two rules leave out the same claim, it spoke of the present in a panel that shows a refused rule, and the label said "They
  stay as judged" beside an example that an older rule had emptied. The eval set page cannot reach these, because a keep there is on the
  answer and the example together. The ninth review also showed that a clock set back makes an older job the newest one, and it named
  more guards that no test caught. The tenth was the last confirm review. It found the three row cases closed. It found that the fix
  for the clock, made in that round, was wrong in two ways: it stamped the job and its examples with a time later than the clock, and
  it made a new job read the result of the one before, so an unreadable result refused the new job. That fix was taken back out, and
  `project.py` is again the text the ninth review read. The tenth review also named tests that passed with a guard weakened, and three
  of those tests were tightened after it. No review has read those last test changes. Every round found something, and most of it
  sat in paths the eval set page cannot reach. What follows is the code as it is now.
  - The engine reads a judgement against a rule in one place, `core._agrees`. A keep is an exception to a rule that matches the item. It is
    no exception when it corrects a tag the rule reads, so that the item is kept as something the rule does not match. A tag the rule itself
    sets does not count, because the expert's value for it is the stance. This holds for leave-out rules and for rules that set a tag.
    `core._corrected_away` is gone: it was one more predicate that each call site had to remember, and three review rounds found sites that
    did not. `core._support` and the ladder (`core._candidates`) both call `_agrees`, and every other place reads the result of `_support`.
  - A correction only takes an exception away. A keep that carries the values a tag-setting rule sets confirms that rule, whatever else the
    expert corrected. So a rule keeps every confirm it had when it was accepted, and a stored log folds the same way on every replay. The
    fourth-round code turned such a confirm into nothing. That could refuse a rule on replay that the log had accepted with four confirms
    and one exception. `scripts/review/check_agrees_monotone.py` read every item, rule and judgement of the synthetic
    pool both ways: 196,748 readings, 11,362 exceptions taken away, no confirm changed. The same script on the fourth-round engine found
    4,030 confirms lost.
  - `core.policy` lists a special case as a one-off unless a rule lists it as an exception. It used to hide every special case that any rule
    matched, so a rejection that only a tag-setting rule matched was shown nowhere.
  - A tidy rule needs three different special cases that side with it. A case that says nothing about the rule does not count, and one case
    named three times counts once. A tidy rule is offered only when its proposal lists no exception. That covers a judgement that
    disagrees with it and a kept example it would empty (`core.suggest`). A rule offered after one judgement still shows such exceptions,
    because there the expert just said what they want.
  - `Proposal.cases_emptied` counts unjudged examples, as it did before the fourth round. The page subtracts it from `flips`, so it must be
    a part of `flips`. A kept example that a proposal empties is counted in `Proposal.kept_emptied`. The page adds the two for the
    sentence on how many examples leave, so that sentence and the one on earlier judgements agree. A way out that revises the keep has no
    exception left to list, and the count is then the only place that says the example leaves. The fourth-round change counted a kept
    example in `cases_emptied` and the page showed "-1 examples". The fifth-round code said "No example leaves the set" beside "1 kept
    example loses its answer and leaves the set". The sentence on earlier judgements now says where a kept example ends ("ends with no
    answer and is not in the set") and leaves the count of departures to the one sentence that has it. A kept example can have been out
    already under an older lesson, and the sixth-round page counted it as leaving again.
  - The row of a keep that does not hold (`exceptionRow` in `app.js`) is drawn in four places: a proposal, a refused rule, a rule in
    force and a contest. It says only what is true in all four: the keep is on the example, the lesson is about its answer, a keep on
    an example does not keep its answer, and a keep on the answer holds against a lesson. Three earlier wordings said where the example
    ends or what brings it back, and each was wrong in one of the four places. Where the example is, the outcome badge on the row says.
    The label above the list says only that these judgements disagree.
  - `Proposal.cases_returned` counts the unjudged examples that were empty and come back. A studio example that leaves or returns takes
    two flips, its answer and the example itself, and the page subtracts both counts from `flips` to say how many examples change.
    Before, retiring a lesson that brought one example back said that two examples change.
  - Ways out (`core._remedies`, `core._fixes`) are changes to the current run. A refused change that moves to another run gets none,
    whatever the reason: the engine holds the other run's pool at that point, and a way out worked out there would not apply here. The
    studio reads the reason and the items of such a refusal, never its ways out. On the current run a refused rule gets ways out when the
    change adds one rule, a refused export gets them for each disputed rule, and a full rule budget gets merges. Each way out is worked
    out against the committed judgements and names every judgement it replaces in `revises`,
    with the number of the entry it replaces, so the page can apply it. The third-review change that carried the refused change's own
    judgements into a way out is taken back out. The page could not apply it.
  - A run publishes its result and ends in one step, under its own lock (`_Run.gate`, `_Run.over`). The result is `draft.json` or
    `error.json`. A stop is asked for under the same lock, so one of the two comes first. A job that was stopped writes no result, even
    when its work was done, and a result that is on disk is never taken back by a stop that came later. `Jobs._live` is the one reading
    of "running", and `running()`, `view()` and `cancel()` use it. So no reader sees a job as running while its result is on disk, a
    second job can start at once, and a run that the app stopped cannot write into the folder of the run that replaced it. Before the
    fourth round a job counted as running until its thread died. The fifth-round code read the result files instead, which left a moment
    where a stop and a result could both land. A stop reads whether the run is over and acts on it under one hold of that lock
    (`Jobs.cancel`). The first sixth-round code read it twice, and the mutation pass showed that no test caught the second read.
    `Jobs.start` admits one job at a time and returns nothing: the caller reads the view. When the app stops (`Jobs.close`) the stop is
    set under the same lock, so the app waits for a result that is being written before it lets go of the home. A run that reads the
    stop after that writes nothing, however long its thread lives. The seventh-round code set the stop with no lock. Then `close` could
    return after its wait of `STOP_SECONDS`, and a run of the old app could still write its result into a home that a new app had
    opened. A result that cannot be stored becomes `error.json` with the reason. A run that fails after it was stopped writes no error,
    so after a restart it reads as interrupted and not as a model failure.
    `Jobs` is internal: the project calls it under the project lock, and jobs start only through `Project.start`.
  - Only the newest job can be started again (`Project.start`). The page shows the newest job, so an older job that ran again would
    work where nobody sees it, and the next request would be told that the model is busy. A second tab that still shows the older
    job gets one sentence: a newer request was made, reload the page. So the running job is always the newest one, as long as the
    clock does not go back between two jobs (see the known limits).
  - `Project._sync` takes every plan on disk when a write calls it. A view passes the job it already read, and a plan job that view read as
    running is left for the next read, so no view holds that job's plan and calls the job running.
  - Every write starts with `Project._settle`: it reads the running job, then syncs. With no job at work the sync has every plan, and no
    job can write one before the write ends, because a job starts only under the project lock. With a job at work its plan can land at
    any moment, so a write that needs the plan to stand still refuses: a new job, an applied result and a removed file answer that the
    model is still working, and a saved plan is refused while a plan job runs. The fifth-round code synced first and asked second, so a
    plan that landed in between was missed.
  - A result is applied (`Project.offer`) only when no job is running, when every set file it read is still there, and when every passage
    its examples cite still holds the text the job read. Material the result does not cite can go, so an import never waits on material.
    Discarding a result needs none of this. A refusal is two short sentences: what happened, and what to do.
  - A set file is known by a digest of its text and its columns. Two set files with the same text and columns stand in for each other.
    Material never stands in for a set file, whatever its bytes. A material file's id comes from its text, so changed material is a new
    file with new passage ids.
  - A proposal that waits is a snapshot of the files as they were when the expert asked to see it. Files that change after that do not
    take it back. The expert previewed it and confirms or discards it.
  - File removal keeps its three guards from the third review: the running check asks the job thread, a file stays while the newest result
    made with it waits, and a file that gave no usable row is not recorded as read.
  - Tests. Engine: the tests from `test_a_keep_that_corrects_the_tag_a_rule_reads_is_no_exception_to_the_rule` to
    `test_a_way_out_counts_a_kept_example_that_it_empties`, and `test_random_corrections_match_the_plain_count_of_support`, in
    `tests/workbench/test_core.py`. The random test compares the confirms and exceptions of every rule with a plain count after each
    accepted change, and it checks each rule that is refused at birth against the same count. It must reach a correction under a
    leave-out rule, both kinds under a tag-setting rule, and a refusal at birth. The older random-history test reaches no correction at
    all. Studio: the tests from `test_a_plan_job_that_ends_after_a_view_synced_...` to the end of `test_jobs.py`, and the tests from
    `test_a_result_made_from_a_file_that_was_removed_since_cannot_be_applied` to the end of `test_remove_file.py`. Page: the five
    proposal checks at the end of `tests/studio/page/check.mjs`, which run the sentences, the exception row and the list of
    disagreeing judgements of the real `app.js`. Each test was seen to fail
    on the code before its fix, or on the fixed code with the one line it guards broken. `scripts/review/mutate.py` breaks one line, runs
    the tests and restores the file. `mutations_engine.json` and `mutations_studio.json` in the same folder list 47 lines, and a named
    test catches each one. `mutate_page.py` does the same for `app.js` on a copy of the page folder, and `mutations_page.json` lists 14
    lines that a named page check catches. The lists hold the narrower lines the seventh review broke by hand: the budget case of a move to another run,
    the kind of the running job in `set_plan`, a late read of the running job in each of the four writes, the lock in `Jobs._live`, and
    a stopped run that still writes an error. They also hold the lines the eighth review named: the lock in `Jobs.close` and in
    `Jobs.cancel`, the refusal of an older job, and a count of returning examples over every flip. A test that must see a thread
    wait (a reader, a stop, the app closing) first waits until that thread has asked for the lock, then gives it one second. Before, a
    fixed pause of 0.3 seconds stood in for that, and a slow thread could pass the test with the lock removed. The close test also
    reads that the run was not told to stop while its result was being written, so a `close` that only waits on the thread fails it.
    One helper in `test_remove_file.py` stopped a job whose replies were all cached, so the job could end
    before the stop, and the test failed about one run in five. It now stops a job that must ask the model something new.
  - Known limits, written down and not fixed.
    - The ladder keeps one rule per set of changed items before it checks that rule the way a commit does. When that rule is refused there,
      a narrower rule with the same effect is not tried, so the ladder can offer nothing. The mechanism is older than this build. It needs a
      kept example whose own answer is unjudged and left out by another rule. A tidy rule that is dropped because it lists an exception
      is dropped the same way, after the one-per-set step, so a second rule with the same effect and no exception is not offered in its
      place. Both fail toward offering less.
    - A correction only takes a keep out of a rule's exceptions. A keep that the expert corrects into a tag a leave-out rule reads is not
      counted as an exception to that rule. It shows as a one-off.
    - A keep that carries what a tag-setting rule sets is a confirm even when the expert also corrected the tag that rule reads. Read
      strictly it says nothing about the rule. It stays a confirm so that stored logs replay.
    - The counts of a proposal are right for rules on answers, and the studio page makes no other rule. A rule on whole examples that is
      sent straight to the API counts an example that returns twice, and it can say that no example leaves the set while examples leave.
    - "Changes N examples you have not judged" counts the answer of a kept example that the proposal empties or brings back. The expert
      judged the example and the lesson acts on its answer, which the expert did not judge.
    - "N earlier judgements disagree and stay as judged" is about the judgements and this change. On the mined-run page an example that
      an older rule already emptied stays empty, and the sentence can stand beside it.
    - The panel for a refused rule shows each row with its outcome as it is now, not as the refused rule would leave it. Older than
      this build.
    - A test that a thread waits for a lock can only bound the wait. A thread held up for more than one second between asking for the
      lock and taking it passes such a test with the lock removed. The tests never fail on correct code for this reason.
    - A request for an older job whose result is ready is refused (409). The page sends none. Before the eighth review it was a no-op.
    - The newest job is the one with the latest start time, read from the clock. When the clock is set back between two jobs, the
      older job reads as the newest: the page shows it, the new job works unseen, and the next request is told the model is busy until
      that job ends. A fix that moved the start time forward was tried and taken back out (tenth review). A right fix orders jobs by a
      counter and leaves every timestamp alone. `Jobs._head` also reads an unreadable `job.json` as no job.
    - A material file's id is eight hex digits of its text's hash. Two texts that share those digits would share passage ids. A result
      is checked against the text of each passage it cites, so such a pair cannot make a result apply to changed material.
    - A file can be added while a plan job runs. The job read the files as they were, and the plan it writes fits those.
    - Two changes to the engine leave its behaviour the same and no test tells them apart: reading an empty `rebase` as no move (an
      empty one is refused earlier), and checking only that a cited passage is present (its id is made from its text).
    - `readable()` in `app.js` swaps a tag or check name that holds an underscore for its words wherever it appears, so a card title that
      contains such a name shows a space there. A fix that skips quoted spans would break engine sentences that quote rule text.

## Open questions and risks
- Is "answer" the right noun? Rule sentences read "Leave out every answer where difficulty is easy".
- Do 4 parallel calls of the model command run faster than 1? `PARALLEL` is a constant because the app has one model option.
- Does `codex exec --output-schema` accept every reply schema? The schemas are closed on the guess that it refuses open maps. No model was called.
- Is 0.8 the right overlap for a near-duplicate, and 6 the right number of checks? Each check costs one ask per 25 examples in every generation.
- Does the answer check by the same model find wrong answers, or does it agree with itself?
- Is text-only material enough for the NBA test? The collective bargaining agreement is a PDF.
- Should `Pool.spec` become `WorkflowSpec | Header` (one `model.py` line) to drop the unread fields? Should version 0 need a confirm step?

## Next implementation step
Write `studio/model.py`, the `sheet.py` stubs and `tests/studio/fake_model.py`, then the property tests for C and L, before any job code.

