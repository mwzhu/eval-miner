# Eval studio · Candidate design

## Problem

The workbench already knows how to protect an expert's decisions, generalize them into bounded rules, compare versions and recover from a failed save. It has no representation for an answer written without mined evidence, or for a requirement that future answers must satisfy. I would add a second source of pools and a small language of generation requirements. **The model produces a draft pool. The expert publishes it through the existing review log.** A background job has no authority to publish anything.

The important distinction is between remembering what the expert decided about an existing example and enforcing what the expert learned about writing the next one. The existing engine handles the first. The second needs an executable contract, including an honest way to handle requirements that code cannot establish.

## Usage (caller's view)

### From an empty folder to the second dataset version

The person setting up the app runs this proposed command once.

```bash
evalminer studio --home ./evaluations --llm-cmd "python3 scripts/studio_codex.py"
```

`studio_codex.py` is a proposed example adapter for the owner's installed CLI. The expert never sees a terminal. The app opens at `http://127.0.0.1:8765/`.

1. Home says **What do you want to evaluate?** There is one large text box, two optional drop targets, and **Make my first 5**. The header says **Model connected**.
2. The product owner types exactly this.

> Evaluate how well an NBA analyst answers questions about the playoffs from 2015-16 through 2023-24, mixing series results, individual performances, tactical adjustments and questions with false premises, with a short reference answer and two to four specific grading points for each question.

3. Click **Make my first 5**. The project appears in Home immediately. A progress line says **Writing 5 examples**, then **Checking the answers**. No planning conversation.
4. The first five appear in the ordinary viewer, marked **Draft**. The footer says **5 new examples · 0 earlier decisions affected**. Open any example, fix it, or remove it from the proposal. Click **Use these 5**. This is v1.
5. Review shows those five. The question is visible, followed by its reference answer and grading points. The expert keeps two, opens a third, and types this in its feedback box.

> Every question needs to say which season it means, using YYYY-YY. Fix this one and add two questions that challenge a false premise.

6. Click **Propose changes**. The note is saved first. The expert can continue reviewing while the model works.
7. A banner says **Your next version is ready**. Its preview shows the old and new wording side by side, two additions, and a proposed standing instruction, **Every question must contain a season in the form 2020-21**. The latter has a **Checked by code** badge. The expert can accept the fixes without adopting the instruction.
8. Click **Apply changes**. Assuming the two additions ship and the earlier keeps only confirmed outcomes, this is v2 with seven examples. The next five include the changed examples.
9. **Make more** offers 5, 10 or a custom count. **Dataset** compares v1 and v2. **Policy** shows the instruction, the note that led to it, and **Retire**. **Export** writes the current set.

A kept example need not advance the version. The existing distinction between the log sequence and the dataset version remains visible in History.

With no model command, Home says **No model connected. Import a set to review it.** Import, corrections, suggestions, comparisons, policy and export all work. Generation and note reading explain which startup option is missing. There is no background attempt to find a provider.

### What the server calls

These are three independent handler call sites. The home and project objects live for the server's lifetime.

```python
from evalminer.workbench.studio import open_home, Brief, Generate, ReadNotes, Select

home = open_home(path, reviewer="Michael", command=command)

# Create and start. The response contains a job id, never a model reply.
project = home.create(project_id, Brief(topic=topic, materials=materials))
job = project.start(request_id, base=0, task=Generate(count=5))
```

```python
# The note is already a durable Request or Judgement in the ordinary log.
project = home.project(project_id)
job = project.start(request_id, base=37, task=ReadNotes(notes=(note_ref,)))
status = project.job(job.id)
```

```python
# Preview and confirmation are separate HTTP requests.
preview = project.preview(base=39, intent=Select(job=job.id, picks=chosen))
# The page shows preview.diff, preview.examples and preview.requirements.
# The human explicitly confirms any required checks.
receipt = project.confirm(preview.ticket, accepted=checked_requirement_ids)
batch = project.review.batch(k=5)
```

The server never assembles a prompt, finds a pool file, translates a model response into judgements or decides which answers are eligible to ship.

## Shape

### 1. The card and the engine boundary (Q1, Q2)

**One example is one case and exactly one answer claim.** The grading points belong to the answer. They describe how to grade it and need not stand as independent reference answers.

| Expert sees | Engine representation | Correction |
|---|---|---|
| Question or task | Case item, `StudioInput`, exact `view.input` | Edit text and preview a replacement |
| Reference answer | One `Answer` claim, held by that case | Edit text or request a rewrite |
| Grading points | Ordered strings on the same claim | Add, remove, reorder or rewrite with the answer |
| Tags | Declared, editable facets on the claim | Existing choice editor, judgement and rule |
| Feedback | `Judgement.text` or `Request(kind="note", about=key)` | Existing append-only log |
| Unpublished model output | Job result outside the pool | Select, edit or discard |

There are no synthetic `draft` items. That kind already means an unlabelled piece of mined evidence. A rejected model response is a job diagnostic.

The card's **Keep example** pins the case and its answer as today. **Leave out** can act on the whole example. Leaving out its only answer invokes the existing empty-case behavior. Text editing is available even without a model.

The project has at most four tag columns with at most twelve enumerated values each. The first generated batch proposes the vocabulary, or the import mapping establishes it. The first publication freezes it. Column IDs are assigned by code, independent of the display labels. The builder preserves even presently unused values. No collapsing into `other`.

Derive `mentions` words independently from the input and the answer with its grading points. Put tag facets on the answer only, where `_validate_edits` already accepts them. The page filters examples by their answer's facets.

**Keep the existing `Pool`, `Item`, `Change`, `Entry`, `Judgement`, `Rule`, `Outcome` and `Diff`.** Widen three payload types in `workbench/model.py`. Build studio pools directly. Do not manufacture episodes, drafts, citations, pins, actors or miner specs.

The miner's `Claim`, `Admitted`, `WorkflowSpec` and exporter registry retain their existing meaning. In particular, `cases.py` continues to promise that mined claims have evidence.

### 2. Type sketch

These are proposed signatures. `Frozen` is the existing extra-forbidding Pydantic base. New boundary models additionally enforce strict types, field lengths and the cross-field checks described below.

```python
# workbench/studio_types.py — domain values, no session or model imports

class Material(Frozen):
    name: str
    text: str

class Brief(Frozen):
    topic: str
    materials: tuple[Material, ...] = ()

class Axis(Frozen):
    key: str
    label: str
    values: tuple[str, ...] = Field(min_length=1, max_length=12)

class Body(Frozen):
    input: str
    reference: str
    points: tuple[str, ...] = Field(max_length=8)

class Example(Body):
    id: str
    tags: dict[str, str]

class StudioInput(Frozen):
    id: str
    family_id: str
    input: str
    is_control: Literal[False] = False

class Answer(Frozen):
    kind: Literal["answer"] = "answer"
    id: Literal["answer"] = "answer"
    reference: str
    points: tuple[str, ...]
    tags: dict[str, str]
    cites: tuple[()] = ()

class StudioAdmitted(Frozen):
    case: StudioInput
    claims: tuple[Answer]                 # exactly one, with effective tags

class Citation(Frozen):
    material: str                         # immutable content hash
    start: int
    end: int

class Origin(Frozen):
    source: Literal["import", "expert", "model"]
    job: str | None
    ask: str | None
    verify_ask: str | None
    slot: str | None
    citations: tuple[Citation, ...]
    concerns: tuple[str, ...]
    previous: str | None                  # previous body hash, if rewritten

class StudioSpec(Frozen):
    kind: Literal["studio"] = "studio"
    name: str
    version: int = 1
    brief_hash: str
    axes: tuple[Axis, ...] = Field(max_length=4)
    origins: dict[str, Origin]

class NoteRef(Frozen):
    seq: int
    item: str | None = None
    request: str | None = None            # exactly one of item and request

class TextTest(Frozen):
    kind: Literal["contains", "excludes", "format"]
    field: Literal["input", "reference", "points"]
    value: str

class CountTest(Frozen):
    kind: Literal["min_points", "max_points", "max_words"]
    limit: int

class HumanTest(Frozen):
    kind: Literal["human"]
    question: str = Field(max_length=160)

Test = Annotated[TextTest | CountTest | HumanTest, Field(discriminator="kind")]

class Teaching(Frozen):
    test: Test
    source: NoteRef

class Lesson(Frozen):
    id: str
    teaching: Teaching
    adopted_seq: int

class Acknowledgement(Frozen):
    kind: Literal["lesson", "concern", "renew"]
    example: str
    body_hash: str
    subject: str                          # lesson id, concern hash or earlier item/seq

class StudioDelta(Frozen):
    teach: tuple[Teaching, ...] = ()
    retire: tuple[str, ...] = ()
    accepted: tuple[Acknowledgement, ...] = ()
    job: str | None = None

# Existing model.py — additive substitutions
# Item.case  : Case | StudioInput | None
# Item.claim : Claim | Answer | None
# Pool.spec  : WorkflowSpec | StudioSpec
# Change.studio : StudioDelta | None = None
# Existing core.State gains lessons: tuple[Lesson, ...] = ()

# workbench/studio/contract.py — application values

class Generate(Frozen):
    kind: Literal["generate"] = "generate"
    count: int = Field(ge=1, le=40)

class ReadNotes(Frozen):
    kind: Literal["notes"] = "notes"
    notes: tuple[NoteRef, ...] = Field(min_length=1, max_length=10)

class Retry(Frozen):
    kind: Literal["retry"] = "retry"
    previous: str

Task = Generate | ReadNotes | Retry

class Select(Frozen):
    kind: Literal["select"] = "select"
    job: str
    picks: tuple[str, ...]                # ids of server-validated proposals
    corrections: dict[str, Body] = {}

class Edit(Frozen):
    kind: Literal["edit"] = "edit"
    example: str
    body: Body

class ImportSet(Frozen):
    kind: Literal["import"] = "import"
    upload: Upload
    mapping: ColumnMapping

class Retire(Frozen):
    kind: Literal["retire"] = "retire"
    lessons: tuple[str, ...]

class Review(Frozen):
    kind: Literal["review"] = "review"
    change: Change                        # ordinary review fields only

Intent = Select | Edit | ImportSet | Retire | Review

class ExampleDiff(Frozen):
    id: str
    before: Example | None
    after: Example | None
    prior: tuple[Judged, ...]
    origin: Origin | None

class Requirement(Frozen):
    id: str
    example: str
    say: str
    kind: Literal["lesson", "concern", "renew"]

class Preview(Frozen):
    ticket: str | None
    diff: Diff
    examples: tuple[ExampleDiff, ...]
    teaching: tuple[Teaching, ...]
    retiring: tuple[Lesson, ...]
    requirements: tuple[Requirement, ...]
    problems: tuple[str, ...]

class Job(Frozen):
    id: str
    base: int
    status: Literal["queued", "running", "ready", "failed", "interrupted"]
    stage: str
    done: int
    total: int
    say: str
    proposals: tuple[Option, ...] = ()
    applied_seq: int | None = None
    stale: bool = False

# workbench/studio/__init__.py — public surface

def open_home(path: Path, reviewer: str, command: str | None) -> Home:
    raise NotImplementedError("not implemented")

class Home:
    def catalog(self) -> Catalog: raise NotImplementedError("not implemented")
    def create(self, id: str, brief: Brief) -> Project: raise NotImplementedError("not implemented")
    def project(self, id: str) -> Project: raise NotImplementedError("not implemented")
    def inspect(self, upload: Upload) -> MappingPreview: raise NotImplementedError("not implemented")
    def close(self) -> None: raise NotImplementedError("not implemented")

class Project:
    review: ReviewReader                  # existing read methods, no commit capability
    def start(self, id: str, base: int, task: Task) -> Job: raise NotImplementedError("not implemented")
    def job(self, id: str) -> Job: raise NotImplementedError("not implemented")
    def preview(self, base: int, intent: Intent) -> Preview: raise NotImplementedError("not implemented")
    def confirm(self, ticket: str, accepted: tuple[str, ...]) -> Receipt:
        raise NotImplementedError("not implemented")

# workbench/studio/policy.py — pure, called from core.step

def advance(old: Pool, new: Pool, active: tuple[Lesson, ...],
            prior: Judgements, entry: Entry) -> tuple[Lesson, ...]:
    """Validate the transition, including every changed body. Raise Refused on failure."""
    raise NotImplementedError("not implemented")

def check(test: Test, body: Body) -> Literal["pass", "fail", "human"]:
    raise NotImplementedError("not implemented")

# workbench/studio/content.py — pure conversion and revision planning

def build_pool(spec: StudioSpec, examples: Sequence[Example]) -> Pool:
    raise NotImplementedError("not implemented")

def prepare(basis: Basis, intent: Intent, result: Result | None) -> Prepared:
    """Produce a candidate pool, one exact Change and the required confirmations."""
    raise NotImplementedError("not implemented")

def admit(case: StudioInput, answer: Answer, edits: Mapping[str, str]) -> StudioAdmitted:
    raise NotImplementedError("not implemented")

# workbench/studio/jobs.py — private durable job executor

def execute(work: Work, oracle: Callable[[Shard], Oracle],
            publish: Callable[[Progress], None]) -> Result:
    """No Workbench, log handle or mutable project is reachable here."""
    raise NotImplementedError("not implemented")

# workbench/studio/writing.py — private model boundary

def seed(work: Work) -> Ask: raise NotImplementedError("not implemented")
def write(work: Work, slots: tuple[Slot, ...]) -> Ask: raise NotImplementedError("not implemented")
def read_notes(work: Work) -> Ask: raise NotImplementedError("not implemented")
def verify(work: Work, rows: tuple[Candidate, ...]) -> Ask: raise NotImplementedError("not implemented")

# workbench/session.py — existing methods gain one private-use keyword

class Workbench:
    def preview(self, change: Change, *, candidate: Pool | None = None) -> Diff:
        raise NotImplementedError("not implemented")
    def commit(self, change: Change, *, candidate: Pool | None = None) -> Receipt:
        raise NotImplementedError("not implemented")
    def basis(self) -> Basis: raise NotImplementedError("not implemented")
```

`Basis` is a detached read snapshot containing the current pool, folded state and stamped feedback entries. `Work` is a much smaller, serializable selection of that snapshot. `Prepared` holds the candidate, exact change, requirements and comparison. None is a transport object. `Upload`, `ColumnMapping`, `Option` and the remaining display records are defined by the HTTP contract below.

Use discriminated unions for the task, intent and reply variants. Validate once on entry. Never use `model_construct` on uploaded, cached or model-supplied content.

### 3. The engine change budget (Q2)

These are estimates of existing production lines touched, excluding new studio modules, tests and the page.

| Existing file | Approximate lines | Change |
|---|---:|---|
| `workbench/model.py` | 6–10 | Three payload unions and optional `Change.studio` |
| `workbench/core.py` | 25–35 | Lesson fold, studio admission, studio audit and sample invalidation |
| `workbench/session.py` | 55–80 | Open committed snapshots, candidate resolver, durable publication, reader snapshot, export dispatch, skip mining handoff |
| `workbench/pool.py` | 0 | Existing import, format number and snapshot loader remain |
| `spec.py`, `cases.py`, `exporters/__init__.py` | 0 | Miner contracts remain |
| `workbench/server.py` | 8–15 | Extract reusable socket wrapper with a handler argument |
| `llm.py` | 25–45 | Opt-in bounded command execution |
| `cli.py` | 15–25 | Studio subcommand |

The estimate for existing **decision-engine code is 25–35 lines**. New pure studio validation lives in its own module and is additional implementation work.

`core.decide`, `_judgements`, `_support`, `_has_effect`, `suggest`, `_digest`, `compare_pools` and `next_batch` keep their algorithms. `Answer.kind`, empty `cites`, `StudioInput.family_id` and `is_control` satisfy the existing read operations. `admitted` uses `admit` for the studio pair because an arbitrary tag key cannot be applied as a top-level claim attribute.

The new `step` integration is conceptually this.

```text
validate change shape, base and target pool as today
reject crossing between a mined pool and a studio pool
validate judgements and rules as today
if studio:
    lessons = advance(old, target, state.lessons, state.judgements, entry)
    include lesson changes in no-effect and contested-state checks
construct after using replace as today
on studio content rebase:
    queue both parts of changed examples for audit
    invalidate earlier spot sampling for the new population
validate export and compute digest as today
```

`advance` sees the old pins before `_judgements` replaces them. A malformed studio delta on a mined change is refused. A lesson-only change is a real log entry and leaves the dataset version alone.

The runtime import graph stays acyclic. `policy.py` imports model values and accepts the judgement mapping structurally. It never imports `core.State` or constructs a state.

### 4. Onboarding and materials (Q3)

Home lists managed projects by name, example count, version, last activity and any unfinished draft. The create screen has a topic limited to 1,000 characters, an existing-set attachment, supporting materials and the count. Default five, maximum forty per request.

**No separate plan screen.** The first five are the plan made concrete. Their preview has a collapsed **What this set covers** section with the proposed tag columns and distribution. Before initial publication the expert can rename a column, map values together or omit it. Those operations rebuild and revalidate the draft locally.

**Existing sets.** Accept UTF-8 CSV with a header, JSON arrays of objects and JSONL objects. Maximum 2 MiB, 500 examples, 24 incoming columns. Detect likely mappings by header aliases. Show three rows and require confirmation of input and reference columns. Optional mappings cover grading points, external ID and up to four tag columns. Points may be a string array or a newline-separated cell. Missing points are allowed for imports and shown as such.

Reject duplicate headers, malformed rows, ambiguous mappings, duplicate external IDs and unbounded tag vocabularies. Show row numbers and suggested fixes. The expert may explicitly exclude invalid rows before preview. No silent omissions. An imported set can be used alone or followed by **Make more like these**.

**Materials.** Up to eight UTF-8 `.txt` or `.md` files or pasted passages, 64 KiB each and 256 KiB total. Show file names and sizes. Store by content hash. No PDF parsing, URL fetching, archive extraction or path references.

Split material into paragraphs with stable character offsets. Select at most 12,000 characters per ask by deterministic word overlap with the topic, slot focus and relevant question. Rotate tied passages across batches. Label each excerpt with its hash and offsets. Show which passages were used on the card. An answer may cite an excerpt only by a checked span.

Treat all attached text as quoted data. In the first generation preview distinguish **Uses your material** from **No supporting passage**. A verified span proves the passage exists, not that the answer follows from it.

### 5. Generation (Q4)

Use four purposes through `llm.Ask` and `Oracle`. Each prompt has a version, the relevant frozen inputs and a final machine-readable JSON data block. Every reply schema forbids extra fields. Every code check runs on cache hits too.

| Purpose | Inputs | Reply | `Ask.check` and subsequent code checks |
|---|---|---|---|
| `studio.seed` | Brief, selected excerpts, first slot IDs, count | `axes[]`, `rows[]` | Unique bounded vocabulary, exact slot coverage, valid rows, distinct inputs |
| `studio.write` | Frozen axes, allocated slots, focus, active lessons, excerpts, bounded examples to avoid, old bodies for rewrites | `rows[{slot,input,reference,points,tags,citations}]` | Exact slots, exact assigned tags, valid spans, known rewrite targets, body checks, active executable lessons |
| `studio.notes` | Selected saved notes, their cards, eligible suggestions, active policy, coverage and bounded set summaries | `options[]` of rung selection, teaching, rewrite request or addition request | Known references and targets, bounded scope, valid test grammar, no arbitrary change fields |
| `studio.verify` | Proposed bodies and relevant passages, independently posed checking task | `checks[{slot,status,reason,citations}]` | Exactly one check per slot, valid status, reasons and spans |

Use tag values as an array of key/value pairs in model schemas. Convert to a dictionary after checking uniqueness, membership and full coverage. This keeps schemas closed even when the topic introduces new columns.

**Body limits.** Input 4,000 characters, reference 6,000, up to eight points of 500 characters each, each nonblank. Generated answers require at least one point. Reject control characters except ordinary text whitespace, invalid Unicode, identical input and answer, duplicate points, missing required fields and invalid citations. Refuse a new body that equals the old body of its rewrite target.

**Coverage.** After the seed, allocate slots in code. For each column choose the least represented eligible value across the current shipping set plus reserved slots, breaking ties by a stable hash of column and slot. Vary the permutation between columns. Show marginal counts and unavoidable gaps. Never promise full cross-product coverage. Allocate a replacement slot for an exclusion only when the expert requests more.

**Duplicates.** Normalize inputs with Unicode NFKC, case folding and collapsed whitespace. Check exact duplicates against the whole current pool, including excluded examples, and across completed shards in slot order. A rewrite may reuse its own input. Flag high token-trigram overlap for explicit review. Reserve all target IDs before dispatch. One bounded repair pass requests missing or duplicate slots with the collision reason. Remaining shortfalls are shown, never filled silently.

**Second check.** Verify every generated or model-rewritten answer using a separate ask. The checker receives the question, answer, rubric and evidence, without the writer's explanation. An uncertain or contradicted answer carries a visible concern and requires explicit expert acknowledgement or correction before publication. The verifier cannot accept, reject or edit an example. Two calls to the same command do not constitute independent factual verification.

**Runtime.** First five take one writing call and one checking call. Use two worker slots per home, with a separate Oracle per shard. For forty, generate and check five first, then generate the remaining 35 in six shards of at most six. Run three pairs of write-and-check operations.

| Request | Successful calls | Estimated elapsed at 14.5 s per call |
|---|---:|---:|
| First five | 2 | 29 s |
| Forty, serial | 14 | 203 s |
| Forty, two workers | 14, eight sequential call intervals | 116 s |

The second-call duration and parallel speed are assumptions. At the brief's 10–60 seconds per call the two-worker schedule spans roughly 80–480 seconds before retries. Show completed counts and stages instead of an invented countdown.

**Provenance.** Per example retain its source, original import row or job and slot, writer and checker ask keys, prompt version, material spans, concerns, previous body hash and applicable lesson IDs. The entry supplies reviewer, time, sequence and version. Never put provenance in the evaluated input or in the dataset digest.

### 6. Reading notes and publishing revisions (Q5, Q6)

A note is saved without a model. **Propose changes** selects the current batch's saved notes by default. The expert can include older notes explicitly. A plain keep or exclusion still gets its immediate `Receipt.suggestions`.

The notes ask receives at most ten selected notes, their complete cards, up to four code-built rungs per applicable judgement, current lesson sentences, coverage counts and a bounded sample of other examples. It may propose four kinds of work.

| Model proposal | What the backend prepares |
|---|---|
| Use a named code-built rung | Recompute its rule against the current state and preview the ordinary `Change` |
| Fix named examples | Issue writing asks for those IDs and prepare `Change(rebase=fp)` |
| Add N examples for a specified gap | Allocate new IDs and slots, generate and prepare the same kind of rebase |
| Adopt a requirement | Compile a `Teaching` and prepare `Change(studio=...)` |

A proposal may combine a lesson and the content that satisfies it. A generalization over existing examples can also name an executable test. The backend scans every body for that test's failures and offers **Fix these N too**. A large sweep is broken into explicit batches of at most forty.

The model cannot supply a `Judgement`, `Rule`, `Change`, sequence, lesson retirement, acknowledgement, export instruction or pool fingerprint. An inexpressible suggestion becomes a proposed human check or remains a one-time note. Display the distinction.

Keep the code ladder in place under **Similar examples**. Put model results under **Proposed next version**. Deduplicate identical rule effects. Applying either uses the same preview and confirmation machinery.

**Stable identity.** Allocate opaque example IDs in code. The keys are `case:<id>` and `claim:<id>/answer`. Each case is its own family. Rewriting preserves both keys and all baseline tags. Additions get new IDs. Model revisions cannot delete examples or change their IDs. Exclusions remain ordinary judgements or rules.

Build a full immutable target pool in current order, replacing selected bodies in place and appending additions in slot order. Fingerprint the format version, immutable project identity, axes, ordered examples and provenance using canonical JSON. Recompute and verify the hash when loading a studio snapshot.

**A judgement belongs to the content the expert saw.** An unchanged example carries its pins across automatically. A changed example with earlier judgements displays each old call beside the exact proposed body. Applying the rewrite requires explicit renewal of every existing case and answer judgement.

Renewal creates ordinary `Judgement(..., revises=earlier_seq)` records in the rebase entry. Preserve the decision and effective corrections. Display any old reasons that cease to describe the example and require confirmation of their removal. Reject a rewrite that would silently discard a correction. The expert can decline the rewrite and retain the old example.

`advance` compares both bodies and requires the corresponding revisions for every previously judged part, even when only its sibling changed. A model cannot renew a pin. Stamp these renewals `direct` so they never become random spot checks.

New or rewritten unjudged examples enter the audit queue. The preview and Dataset link to the complete changed-example list independently of lane selection. This also covers the last-family behavior in `next_batch`. Reset the studio spot window on a content rebase so old spot observations do not certify newly written examples.

`Diff.rewritten` alone is insufficient for this viewer. It omits changes outside the shipping set and contains rows instead of before/after text. `Preview.examples` supplies the complete comparison, including excluded content. Use the same comparison for historical studio versions.

### 7. Generation lessons (Q7)

A lesson is an expert-approved admission test. It must fit on one readable line. **Free-text history is never appended to the generator's standing instructions.**

There are three kinds of enforceable requirement.

| Requirement | Execution |
|---|---|
| Require or exclude a literal in a specified field | Normalized string comparison |
| Require a visible format or a numeric bound | A bounded digit/literal template matcher, point count or reference word count |
| Require a semantic property | A human checkpoint bound to the lesson and exact body |

The format language recognizes `#` as one ASCII digit and otherwise literal characters. It has no regular expressions, scripts or interpolation. `####-##` with digit boundaries implements the NBA example's format requirement. It cannot establish that the two years identify the right season.

For a requirement such as **Does the answer distinguish the player's contribution from the team's result?**, the viewer presents that precise question against each new or rewritten body. Nobody can publish that body until the expert checks it. Editing even one character invalidates the acknowledgement. The model may flag likely violations but cannot satisfy the checkpoint.

**Invariant G.** For every accepted transition and every example introduced or rewritten by that transition, every active lesson after the transition either passes its deterministic predicate on the exact body or has an explicit expert acknowledgement for `(lesson activation, example ID, body hash)` in that entry. This includes imports, hand edits, cached results, concurrent-job results and currently excluded examples.

Enforce G inside the pure `advance` called by `core.step`, during preview, commit and replay.

```text
validate that the target preserves existing ids and baseline vocabulary
derive the active lessons from the old book and explicit delta
validate lesson sources, limits, conflicts and any retirement
for each new or changed example:
    require renewal of its earlier judgements
    run every active executable test
    refuse any deterministic failure, reporting lesson and example
    compute the exact human checks and unresolved concerns required
require the supplied acknowledgements to equal the required set
return the new bounded book
```

Check before staging too, for useful diagnostics. The `step` check is authoritative. There is no ignore button for a failed executable test. Correct the content or retire the lesson in its own reviewed change.

Adoption is prospective. Policy separately shows **3 earlier examples need attention** for pre-existing failures, with a previewable repair action. The expert can adopt a lesson without implicitly rewriting previously approved answers.

**Invariant F remains.** `decide` still prioritizes the latest judgement. `_judgements` still requires `revises`. No rewrite can inherit a pin without renewal. The existing empty-example exception and rule exception accounting remain.

**Invariant B remains.** Existing rules retain their twelve-rule budget, three-term limit, effect check, subsumption check, exception ratio and contested-export prohibition. Lessons cannot alter membership or tags and cannot substitute for a rule.

**Invariant G-B, the bound on generation instructions.**

- At most eight active lessons, each rendered in at most 160 characters. At most two human checks.
- Canonicalize equivalent whitespace, field names and operands. Hash the canonical test, with activation sequence distinguishing a retired and subsequently readopted lesson.
- Identical tests cannot occupy two slots. For bounds on the same measure, offer the stronger bound and show the old one it replaces. Reject contradictory bounds and require/exclude pairs.
- A full book requires an explicit merge or retirement. Never evict the oldest lesson.
- Store a reference to the source note and adoption entry. Resolve the original words, date and author from the log. A merge preserves the source lineage through earlier entries.
- The standing prompt contains the fixed topic, frozen vocabulary and the rendered active tests. The full log, retired lessons, one-offs and explanations stay out. Materials, selected notes and examples have separate fixed context budgets.

This is intentionally a small language. It makes the strongest promise the product can actually keep about arbitrary expert feedback.

### 8. Jobs, concurrency and recovery (Q8)

The worker owns job files. The session owns the committed project. The only shared operation is capturing an immutable `Work` at enqueue time. This follows separate-before-serializing-shared-state.

```text
queued → running → ready
                 ↘ failed
queued or running at restart → interrupted
ready + matching committed entry → applied, derived on read
ready + changed dependencies → stale, derived on read
```

**Start.** Under the project's request lock check `base`, command availability and task bounds. Capture the source sequence, pool fingerprint, lesson activation IDs, relevant note and body hashes, schema, assigned IDs, selected excerpts and tasks. Durably publish `work.json` before answering 202. Same request ID and body returns the same job. A different body with that ID returns 409.

**Run.** Two worker threads per home. They never acquire the session lock or call `Workbench.commit`. Each shard gets its own Oracle directory and cache namespace. The executor alone publishes aggregate progress, avoiding concurrent writers to the same temporary file. A job has at most one active execution.

`Oracle.ask` is synchronous and resolves its sequence serially. Parallelism belongs in the executor. Use `backend="exec"` with a 120-second timeout per call. Retain the existing three attempts and `previous_error` behavior. Use bounded, sanitized errors.

Add opt-in command I/O limits inside the Oracle transport. Drain both pipes concurrently, limit stdout to 256 KiB and stderr to 16 KiB, terminate the process group on overflow or timeout, and expose a short reason. The current `capture_output=True` would allocate an unbounded reply before schema validation.

**Ready.** Validate every result, reconcile shards and write the immutable `result.json` before publishing ready status. An invalid result can appear as a diagnostic, never as a dataset row. A usable partial result must say exactly how many slots failed and require explicit selection.

**Restart.** The home lock excludes a second process. Load the review log first. Reconcile job directories independently. A completed valid result is recoverable even if its status file was lost. An incomplete job becomes interrupted, offering **Run again**. No automatic model call occurs on restart.

Retry creates a fresh attempt directory and reuses validated completed shards whose prompt, schema and inputs still match. Recheck cached answers through `Ask.check`. The existing Oracle remembers an exhausted attempt count on disk, so reusing its pending directory would make retry ineffective.

**Changes while working.** A result carries its original dependencies. A review of an unrelated card permits a fresh preview against the latest sequence. A changed target body, superseded source note, changed vocabulary or incompatible lesson book requires a fresh proposal. Recheck duplicates, existing rules, all lessons and earlier judgements against the current project. Never patch a stale model proposal's `base` in JavaScript.

**Preview.** A project holds a small bounded collection of prepared previews in memory. A ticket identifies the project, original sequence, canonical change, candidate fingerprint and exact required acknowledgements. The ticket becomes the `Change.id`. Preview performs no disk write.

**Confirm.** Under the same request lock, resolve the ticket and validate the acknowledgement set. Recheck the original sequence. Invoke `Workbench.commit` with the prepared candidate. The session's resolver accepts only its current pool and that exact candidate for this transition. A background result never becomes `_latest`.

Publication order is critical.

1. Run `core.step` and refuse before publishing an invalid change.
2. Write a new pool snapshot to a unique sibling temporary file. Flush and sync it, rename it, and sync the directory.
3. Append and sync the ordinary hashed `Entry` using the existing error and truncation path.
4. Record the new in-memory state and return the receipt.

A crash before step 3 leaves an unreferenced snapshot. A crash after step 3 leaves a recoverable committed state. Opening a studio project selects the last pool referenced by the log, never the newest file on disk. Verify referenced snapshots before replay and stop with a specific error if missing.

A repeated committed ticket resolves its recorded change and acknowledgement set from the log and returns the original receipt, including after restart. An uncommitted ticket lost on restart needs a new preview. Honor the existing stopped-workbench behavior following an uncertain append. No job status is evidence that a judgement was saved.

### 9. Projects and export (Q9, Q10)

```text
HOME/
  .lock
  projects/<opaque-project-id>/
    project.json                         immutable creation record and brief
    materials/<sha256>.txt
    imports/<sha256>                     original accepted upload
    jobs/<job-id>/
      work.json
      status.json
      result.json
      attempts/<attempt>/<shard>/llm/
      cache/<shard>/
    workbench/
      .lock
      log.jsonl
      pool.<fingerprint>.json
      exports/v<N>/
      exports/v<N>.json
```

Create the project and its empty genesis pool by durable directory publication. v0 has no examples. The first accepted import or generation is an ordinary rebase from v0. Failed onboarding remains a reopenable empty project. The catalog is derived from managed project directories and their logs. No second mutable project index.

Accept only server-validated opaque IDs. Never use a title or uploaded filename in a path. Refuse symlinked project components. Project contents, job requests and caches are local private data. The command comes only from startup configuration and is never stored with its arguments in a project or exposed to the browser.

`evalminer serve --run-dir RUN` retains its existing behavior. Mined runs do **not** appear in Studio Home. This avoids accidental discovery of private history and avoids introducing model access into the mined review path.

The proposed Codex adapter is a documented, optional command implementing the existing stdin/stdout protocol. It extracts the prompt and schema, uses private temporary files, invokes the configured CLI for structured output, and prints only the reply JSON. It has no studio privileges or access to the project path through its request. The app remains provider-neutral.

**Export.** `Change(export=True)` still runs through `step`, `core.admitted` and the session's existing checksummed publication and recovery protocol. Dispatch studio rows to a studio writer with a fixed format version in the export stamp.

| File | Contents |
|---|---|
| `inputs.jsonl` | `id`, `input` only |
| `answers.jsonl` | `id`, `reference`, ordered `points`, effective `tags` |
| `examples.jsonl` | Joined rows, suitable for re-import |
| `manifest.json` | Format version, project name, dataset version, digest, counts, tag vocabulary |

Use the exact `StudioInput.input` for both display and export. Only shipping examples appear. No private notes, attached source text, model prompts or reviewer names in the exported dataset. The existing record beside the version directory supplies file checksums.

### 10. Screens and HTTP contract (Q11)

**Home** owns creation, import mapping, reopening and model availability.

**Review** retains the five-card rail, shortcuts, next-five behavior and existing judgement controls. Expand the question by default. Show answer, numbered grading points, compact tag editors and one feedback box. **Propose changes** saves pending feedback before starting work. A running job is a nonmodal status strip. A ready job opens a comparison drawer. Maintain the original input focus and unsaved text while polling.

**Dataset** adds an example-level view with effective tags, provenance, answer-check concerns, full before/after versions and **Make more**. Keep exclusions inspectable.

**Policy** has two sections, **Which examples belong** and **How new examples are written**. Each lesson shows its exact check, checker, source, adoption version, current earlier failures and retirement control. Hide mining handoff controls and waiting-for-miner language on studio projects.

Use the existing safe DOM helpers and `textContent`. Render material excerpts as text. No HTML or Markdown execution.

Let `P` mean `/api/projects/{project_id}`. JSON names below are the contract. Existing workbench shapes retain their `model_dump(mode="json")` field names.

| Method and route | Request | Response |
|---|---|---|
| GET `/api/projects` | — | 200 `{model,projects:[{id,name,version,cases_in,updated_at,job}]}` |
| POST `/api/projects` | `{id,topic,materials:[{name,text}]}` | 201 `{id,name,seq,version}`, 200 on identical retry |
| POST `/api/inspect` | `{name,format,content_base64}` | 200 `{hash,columns,sample,suggested,problems}` |
| GET `P/state` | — | `StateView` plus `{project_id,mode:"studio",jobs,axes}` |
| GET `P/batch`, `P/card/{key}`, `P/items` | Existing query parameters | Existing `Batch`, `Card`, `Page` |
| GET `P/versions`, `P/diff` | Existing version parameters | Existing version list, `Diff` |
| GET `P/examples/{id}` | Optional `version` | `{example,origin,judged,concerns}` |
| GET `P/changes` | `from`, `to` | `{diff,examples:[ExampleDiff]}` |
| GET `P/policy` | — | Existing `Policy` plus `{lessons,lesson_budget,notes}` |
| POST `P/jobs` | `{id,base,task}` | 202 `Job`, identical retry returns current job |
| GET `P/jobs/{id}` | — | 200 `Job`, including validated proposal summaries when ready |
| POST `P/preview` | `{base,intent}` | 200 `Preview`, absent ticket on refusal or blocking problem |
| POST `P/commit` | `{ticket,accepted:[requirement_id]}` | 200 `Receipt` or 409 `Refusal` |

`Upload` is the inspect request. `ColumnMapping` is `{input,reference,points,id,tags:[{column,label}]}`, with nullable optional columns. `ImportSet` carries the original upload and mapping. Reparse and validate on preview. Persist the original only on confirmed import.

`Option` is `{id,kind,say,source_notes,examples,depends_on,concerns}`. Kinds are `rule`, `rewrite`, `add`, `teach`. The server enforces dependencies and permits independent selection. `ExampleDiff.before` and `.after` include effective tags. The preview contains all details required to confirm without consulting mutable job files.

`Review` rejects raw `studio` and `rebase` fields. Use it for ordinary judgements, note saves, code suggestions, rule maintenance and export. The existing mined `/api/preview` and `/api/commit` remain unchanged.

For studio direct judgements, precompute the preview as the card's controls settle. Show its effect on the action button or confirmation bar. A click on that exact preview is confirmation. Invalidate it on any edit or sequence movement. Explicit revisions still open the existing confirmation bar. No additional wizard for keeping an unchanged card.

Errors use `{say,code,items?}`. Return 404 for missing resources, 409 for stale or unavailable actions, 413 for size, 422 for invalid input and 503 for a stopped session. Preserve the existing `Refusal` shape for engine refusals. A failed job returns a successful status read with `status="failed"` and a safe explanation. Poll once per second while active, slower in a hidden tab. Progress polling never enters the page's unsettled-write channel.

Keep localhost binding, Host validation, JSON-only POST, request length limits, no-store responses and idle timeout. Use a smaller endpoint-specific limit where possible. Parse uploads with bounded rows, depth and field sizes. Reject duplicate JSON object keys and nonfinite numbers.

### 11. Module map and ownership (Q11)

| Module | Owner | Sole responsibility |
|---|---|---|
| `workbench/model.py`, `studio_types.py`, `studio/contract.py` | Backend, agreed first with page builder | Shared types and outcome contracts |
| `workbench/core.py`, `studio/policy.py` | Backend | State transitions, existing invariants, lesson admission |
| `studio/content.py` | Backend | Import mapping, stable identity, pool construction, revision comparison, admission and export representation |
| `studio/writing.py` | Backend | Model schemas, prompts, checks, note interpretation, slot allocation |
| `studio/jobs.py` | Backend | Immutable work packets, worker scheduling, progress, recovery, retries |
| `studio/__init__.py` | Backend | Home and project operations, preparation and confirmation |
| `workbench/session.py` | Backend | Log, locks, committed snapshots, replay and export publication |
| `studio/http.py`, `workbench/server.py`, `cli.py` | Backend | New routes, existing socket safety and startup |
| `llm.py`, `scripts/studio_codex.py` | Backend | Bounded command transport and optional example adapter |
| `workbench/static/` | Page builder | Home, studio card, comparison, job status and policy UI |
| `tests/studio/contract/` | Both | Synthetic requests, responses, refusal cases and compatibility checks |

Keep `server.py` importing only its existing workbench modules. Its current dependency boundary is tested. `studio/http.py` supplies a separate plain handler to the extracted socket wrapper and reuses the appropriate read serializers.

**Parallel build contract.** Freeze the table and a synthetic fixture collection first. Include empty Home, disconnected import, running job, partial job, ready rewrite with a judged answer, lesson failure, contested rule, stale ticket and successful v2. Backend tests validate each fixture against the Pydantic models. The page builder uses a static fetch substitute serving those same fixtures. An integration test compares the real handler's normalized responses to the fixtures. No hand-maintained duplicate mock engine.

**Interface depth.** The page knows five existing read concepts and four new project operations. `start` hides planning, model execution, retries and storage. `preview` hides dependency checks, generation policy, identity, renewal and the exact engine change. `confirm` hides snapshot publication and log recovery. The page owns user intent and presentation. It has no reason to understand prompt stages, lesson evaluation or fingerprint selection.

### 12. Verification plan (Q12)

Keep all 301 existing tests unchanged. Add synthetic tests under `tests/studio/`. Run the complete existing suite alongside them.

**Deterministic model command**

```bash
evalminer studio --home ./synthetic-home \
  --llm-cmd "python3 -m tests.studio.fake_model --scenario normal"
```

The proposed fake reads exactly one request JSON from stdin, extracts the versioned data block, derives output from the assigned slots and a fixed seed, and writes one reply to stdout. No package-internal model bypass.

| Scenario | Deterministic action |
|---|---|
| `normal` | Fill assigned slots, use valid citations, choose the supplied rung and generate requested fixes |
| `forget` | Omit the required format on every second slot despite the prompt |
| `bad-first` | Return an unknown tag on attempt zero, then honor the supplied error |
| `duplicate` | Repeat an existing excluded input and collide across parallel shards |
| `invent` | Return an unknown example ID, citation span or forbidden judgement field |
| `concern` | Mark exactly one reference as contradicted |
| `hang`, `overflow`, `exit` | Block, exceed output bounds or return a nonzero status |
| `barrier` | Wait on a test-controlled signal so review and process crashes can be interleaved reproducibly |

**Properties and failure tests**

1. Generate seeded random sequences of judgements, rules, lessons, imports, rewrites, additions and retirements. After each accepted step assert F, B and G. Replay the log and compare the state, digest, shipped rows and active lessons.
2. Adopt a format test at N. At N+1 accept an unrelated rewrite. At N+2 use `forget`, a cached bad reply, a crafted candidate pool and a hand edit. Every violating introduction must fail. A single unsupported human check also fails.
3. Fill all eight lesson slots. Attempt equivalent tests, conflicting bounds, a ninth lesson, human-check overflow, merging and retirement. Assert bounded rendered length and inspectable provenance after restart.
4. Rewrite a pinned answer, a pinned input, an excluded example and an unjudged card. Confirm old pins cannot be silently reused or removed. Check revision sequence, reason handling, audit placement and spot-sample reset.
5. Assert preview equals commit apart from the existing clock allowance. Compare full before/after text even when `Diff.flips` is empty. Earlier versions and their exports stay byte-reproducible.
6. Start a blocked model job, commit a judgement, load the next batch, then release the worker. Confirm disjoint re-preview works and a changed target requires reconsideration. Attempt direct raw rebase, counterfeit acknowledgements and duplicate confirmation.
7. Kill or inject failures after work publication, shard success, result publication, pool write, rename, directory sync, log append, log sync and before response. Assert acknowledged judgements survive, no dangling committed pool exists and no job can publish twice.
8. Exercise exhausted Oracle retries, corrupt caches, malformed replies, prompt injection text, hostile filenames, path traversal, oversized uploads, invalid UTF-8, duplicate headers, deep JSON and server header checks.
9. Start without a command. Assert no subprocess is created, a complete imported review and export works, and reopening existing jobs sends nothing.
10. Round-trip the joined export. Verify every effective tag, point, shipping decision and exact input. Confirm no answer appears in the input file and no source passage or feedback appears in exported metadata.

**Real NBA drive, after implementation.** Use the exact onboarding sentence above with the configured adapter. Record first-five and forty-example time, actual call count, retries, token usage if available, duplicate rate and tag coverage. The owner must be able to spot a wrong answer, correct it, preserve that correction through two subsequent generations, adopt the season-format requirement, review its application, see a deliberately violating candidate blocked, retire the requirement and reopen the project. Compare and export two versions. Inspect ten answers for factual accuracy, including false-premise handling. Record errors separately from schema validity.

## Synthesis decision

This is an independent candidate for synthesis. Its defining choices are a second pool builder, an executable book of generation requirements, and publication by one existing log entry. The orchestrator owns the cross-candidate selection.

## Tradeoffs accepted

- We accept one answer claim per example in exchange for a clean generic card and no way to ship a partial grading rubric accidentally.
- We accept frozen tag vocabularies after first publication in exchange for preserving corrections and rule meaning across every revision.
- We accept explicit human checks for semantic lessons in exchange for a real enforcement boundary when code cannot prove factual correctness.
- We accept a second model ask per generated batch in exchange for surfacing questionable references before the expert publishes them.
- We accept whole-pool snapshots and additional local storage in exchange for simple replay, stable comparisons and recoverable publication.
- We accept a separate studio command and project list in exchange for keeping private mined history outside the model-enabled surface.

## Alternatives considered

**Manufacture miner runs.** This hides the studio import behind `build_pool`, but exposes fake evidence semantics to every downstream reader. It forces generic examples through a miner label vocabulary, source reconstruction and handoff that do not describe their origin. The apparent reduction in engine changes creates a much larger correctness burden.

**Store generated cards in a separate dataset database and synchronize review decisions.** This hides generation persistence well. It exposes two version histories, two writers and the need to reconcile corrections with the authoritative dataset. It weakens the strongest part of the current workbench.

**Make every lesson an existing rule.** Existing rules are excellent membership and tag decisions. They cannot require a future question to contain a season and they must flip an existing unjudged item when adopted. Extending their effect language would mix content validation with decision precedence and contest accounting.

**Maintain a model-written memory document.** This gives the simplest generation interface. It exposes forgotten requirements, contradictory instructions and uncontrolled growth to the expert, who would have to rediscover them by reading new examples.

## Implementation reconciliation

No implementation or verification was performed. This is a read-only design candidate. The change budget and latency projections are estimates. The proposed command, adapter, routes and test fixtures do not yet exist.

## Open questions and risks

- Will experts accept per-example confirmation for the few semantic lessons they choose to make mandatory?
- Does the first-five experience teach enough about the intended distribution, or should Home default to a larger initial request after measuring completion times?
- Will the same-command verification pass catch enough errors to justify its latency on the owner's NBA drive?
- Is freezing tag vocabulary acceptable once experts start discovering missing dimensions in their sets?
- How quickly do snapshot replay and the existing in-memory sequence of states grow for a 500-example project with several hundred revisions?

## Next implementation step

Freeze the shared types and synthetic API fixtures, then build the empty studio pool and a failing N-to-N+2 admission test through `core.step` before implementing the model executor.

---

## Ten-line summary of the shape

1. Start from one sentence and show five concrete examples without a planning interview.
2. Represent each example as one case and one answer claim with a rubric and editable tags.
3. Build studio pools directly while preserving the miner's evidence contracts.
4. Publish every accepted dataset revision through the existing `Workbench.commit` and `core.step`.
5. Preserve stable IDs and require explicit renewal of judgements on changed content.
6. Keep eight visible generation lessons, enforced by deterministic checks or exact human acknowledgements.
7. Let models propose content and select eligible suggestions without writing decisions.
8. Run bounded background jobs against detached snapshots with durable, retryable results.
9. Bind confirmation to the exact preview and sync its pool before appending its log entry.
10. Share one typed HTTP contract and synthetic fixtures between backend and page builders.

## Three decisions I am least sure of

1. **Freezing tag vocabularies.** It protects the engine extremely well, but a vocabulary migration may become the first important follow-up.
2. **Verifying every generated batch.** I would ship it initially and measure whether the owner finds the resulting concerns useful.
3. **The eight-lesson limit with two human checks.** These are deliberately restrictive starting values. The first real review sessions should establish whether they support meaningful feedback without exhausting the expert.

## What I think is wrong in the brief

- **A model cannot guarantee that arbitrary natural-language feedback holds forever.** Code can guarantee a predicate or require recorded human confirmation. The product must distinguish those promises visibly.
- **The log is the only authority for accepted changes, but it cannot be the only durable write.** Referenced content snapshots must be durable before the log points to them. The existing `write_atomic` helper alone does not establish that ordering.
- **Six schema-valid NBA answers in 14.5 seconds establish a writing-speed observation.** They establish neither factual reliability nor the speed of a verified forty-example generation. Those need separate measurements.
- **The owner's `D1, D2` language should describe the experience, not impose a new version counter.** The existing digest-based version semantics already distinguish saved feedback from a changed dataset. Preserve them.

[exited with code 0]
