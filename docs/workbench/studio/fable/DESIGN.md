# Eval studio: design (fable candidate)
The model is a second miner. A model job writes a run folder. A revision is a re-mine. A lesson is a rule. The engine sees pools and `Change`s, as it
does today. No line of `core.py`, `model.py` or `pool.py` changes, and no existing test changes.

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
- **Policy**: the rules as today, the waiting lessons with **Retire**, and "What the model is told" (the brief with its size).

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

## Synthesis decision
Filled in by arena.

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
Nothing yet.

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

