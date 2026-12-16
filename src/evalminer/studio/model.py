"""The studio contract. Every type the studio page, the studio server and the studio core share lives here.

Wire JSON is `model_dump(mode="json")` of these types, with no renaming. Change it only together with
docs/workbench/studio/DESIGN.md.

Vocabulary. A *project* is one eval set on one topic. A *plan* says what the examples look like and which
tags they carry. A *job* is one run of the model. A job never changes the set. It leaves a *draft*, and a
*proposal* turns a draft into one engine `Change` that the expert confirms. A *check* is a yes or no
question the model answers for every example. A *lesson* is an engine rule that came from a note.

The stream (docs/workbench/studio/STREAM.md). An *instruction* is what the expert types into the one box,
about one example or about the whole set. An *edit* is text the expert typed on an example. A *landing* puts
an edit or the result of an instruction into the set at once: one new revision and at most one engine change,
inside one request. A *preference* is a line an instruction asked the model to remember.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, StrictInt, model_validator

from evalminer.timeline import Frozen
from evalminer.workbench.model import Change, Diff, ItemKey, Receipt, Rule

MAX_AXES = 3
MAX_VALUES = 8
MAX_CHECKS = 6
BRIEF_CHARS = 4000
"""The most the model is told as standing instructions: plan lines, lessons and checks together."""
BATCH = 8
"""Examples asked for in one model call."""
PARALLEL = 4
"""Model calls that run at the same time."""
NEAR = 0.8
"""Two inputs whose word sets overlap by this share or more are near-duplicates."""

SAY_CHARS = 2000
"""The most characters in one instruction."""
MAX_GROWN = 40
"""The most new examples one instruction asks for, and the most the notes of one job ask for together."""
MAX_PREFS = 6
"""The most preferences the model is told. The newest win."""
PREF_CHARS = 160

JobKind = Literal["plan", "generate", "revise", "import"]
"""The jobs a page can start with POST /api/studio/jobs. An instruction is started with POST /api/studio/say."""
JobState = Literal["running", "ready", "failed", "interrupted", "cancelled", "used"]
ColumnRole = Literal["input", "answer", "points", "title", "tag", "ignore"]


class ModelInfo(Frozen):
    connected: bool
    label: str = ""
    """The model command with its folder stripped, for display."""
    why_not: str = ""
    """When not connected: what to start the app with."""


class NoteRef(Frozen):
    """The expert's words and where they said them. `item` is None for a note about the whole set."""

    seq: int
    on_version: int
    text: str
    item: ItemKey | None = None
    title: str = ""
    nth: int = 0
    """Where the words are in change `seq`: its judgements in order, then its requests. With `seq` it names one note."""


class Unread(Frozen):
    """A note the model did not act on, and why."""

    note: NoteRef
    why: str


class Axis(Frozen):
    """One tag and its values. Code spreads new examples evenly over the values."""

    name: str
    values: tuple[str, ...] = Field(min_length=2, max_length=MAX_VALUES)


class Check(Frozen):
    """A yes or no question that the model answers for every example. It becomes a facet that rules can use."""

    name: str
    question: str
    bad: Literal["yes", "no"]
    """The answer that breaks the lesson."""
    born: int
    """The revision that first carried it."""
    note: NoteRef | None = None


class Lesson(Frozen):
    """A rule the engine would refuse today because it changes nothing yet. It waits for its first match."""

    rule: Rule
    note: NoteRef
    born: int


class Plan(Frozen):
    task: str
    """What the evaluated system is asked to do."""
    input_style: str = ""
    answer_style: str = ""
    guidance: str = ""
    """Advice in the prompt and no more. Only a lesson is a gate."""
    axes: tuple[Axis, ...] = Field(default=(), max_length=MAX_AXES)
    checks: tuple[Check, ...] = Field(default=(), max_length=MAX_CHECKS)
    waiting: tuple[Lesson, ...] = ()
    count: int = Field(default=40, ge=1, le=400)


class NewProject(Frozen):
    sentence: str = ""
    """What the expert wants to evaluate, in their words."""
    name: str = ""


class Upload(Frozen):
    role: Literal["set", "material"]
    name: str
    text: str
    mapping: dict[str, ColumnRole] = {}
    """For a set: column name -> role. Empty means "guess". Sending a set again with a mapping replaces the file."""


class ColumnView(Frozen):
    name: str
    role: ColumnRole
    sample: tuple[str, ...]


class FileView(Frozen):
    id: str
    role: Literal["set", "material"]
    name: str
    chars: int
    rows: int = 0
    columns: tuple[ColumnView, ...] = ()
    problems: tuple[str, ...] = ()
    used: bool = False
    """The open set was made with this file, so it stays and has nothing more to import."""


class JobRequest(Frozen):
    id: str
    """Chosen by the page. The same id is the same job."""
    kind: JobKind
    count: int | None = None
    """For `generate` once a set exists: how many more examples to write. None means the plan's count."""


class Step(Frozen):
    say: str
    done: int
    of: int


class JobView(Frozen):
    id: str
    kind: JobKind
    state: JobState
    say: str
    steps: tuple[Step, ...] = ()
    started: datetime
    finished: datetime | None = None
    written: int = 0
    left_out: int = 0
    failed_asks: int = 0
    error: str = ""
    """One sentence, and what to do next."""


class ExampleView(Frozen):
    """The text of one example, for a proposal. The new pool is not the open pool, so the page cannot fetch its card."""

    key: ItemKey
    title: str
    input: str
    answer: str
    points: tuple[str, ...] = ()
    tags: dict[str, str] = {}


class Proposed(Frozen):
    """One part of a proposal. The expert can untick it unless it is locked."""

    id: str
    kind: Literal["lesson", "fix", "new", "plan"]
    say: str
    notes: tuple[NoteRef, ...] = ()
    rule: Rule | None = None
    check: Check | None = None
    """On a lesson about meaning: the question the model answered for every example."""
    before: ExampleView | None = None
    after: tuple[ExampleView, ...] = ()
    locked: bool = False
    """A waiting lesson that now has a match. The expert drops it only by retiring it."""
    waits: bool = False
    """A lesson that changes nothing yet. It is kept and waits whether or not it is ticked; `problem` says so in words."""
    problem: str = ""
    """The engine's refusal of this part, in its words."""


class Offer(Frozen):
    job: str
    parts: tuple[str, ...] | None = None
    """None accepts every part. () discards the proposal."""


class ProposalView(Frozen):
    job: str
    parts: tuple[Proposed, ...]
    accepted: tuple[str, ...]
    unread: tuple[Unread, ...] = ()
    change: Change
    """What the page sends to POST /api/commit."""
    diff: Diff
    """The engine's preview of `change`."""


class BriefLine(Frozen):
    """One line of what the next job tells the model."""

    say: str
    source: str
    """plan | rule:<id> | waiting | check:<name> | pref:<instruction id>"""
    note: NoteRef | None = None


class Pref(Frozen):
    """A line the model is told on every later ask. `id` is the instruction it came from."""

    id: str
    say: str


class PrefView(Pref):
    """A preference as the Policy screen lists it."""

    text: str
    """The words of the instruction it came from."""
    told: bool
    """False when the brief had no room for the line, so the next ask goes without it."""


class ProjectCard(Frozen):
    id: str
    name: str
    sentence: str
    stage: Literal["setup", "open"]
    """setup: no set yet. open: the review loop is available under /p/<id>/."""
    version: int = 0
    examples: int = 0
    trust: float = 0.0
    job: JobState | None = None


class Home(Frozen):
    model: ModelInfo
    projects: tuple[ProjectCard, ...]


class StudioView(Frozen):
    """Everything the studio parts of the page show. Every studio route returns it."""

    project: ProjectCard
    model: ModelInfo
    files: tuple[FileView, ...] = ()
    plan: Plan | None = None
    job: JobView | None = None
    proposal: ProposalView | None = None
    notes_unread: int = 0
    """Notes the expert wrote since the last revision."""
    notes: tuple[NoteRef, ...] = ()
    """Those notes, oldest first, so the page can show what the next job will read."""
    brief: tuple[BriefLine, ...] = ()
    prefs: tuple[PrefView, ...] = ()
    """What the model remembers from the instructions, oldest first. `StreamView.prefs` has the same lines."""
    working: int = 0
    """Instructions that wait or run. The page keeps polling while this is above zero."""
    to_land: int = 0
    """Instructions whose result is ready. The page posts /api/studio/land when this is above zero."""
    stream: str = ""
    """`StreamView.tag` as it is now. The page fetches the stream again when it moves."""


SayScope = Literal["one", "all", "new"]
"""one: change the example the expert had open. all: the model decides what the words ask of the whole set.
new: write `count` new examples, and change no example the set has."""
SaidState = Literal["queued", "running", "ready", "landed", "answered", "failed", "stopped", "undone"]
"""queued: waits for another instruction on the same example, or for the set to be free. ready: the model is
done and the page has not posted /land yet. landed: its changes are in the set. answered: the model replied and
changed nothing. undone: it landed and the expert took it back."""


class Say(Frozen):
    """What the expert typed into the instruction box."""

    id: str
    """Chosen by the page. The same id is the same instruction, so a resend never runs twice."""
    text: str = Field(max_length=SAY_CHARS)
    """Scope new: what the new examples should cover, or empty for more of what the plan asks for."""
    scope: SayScope
    target: str | None = None
    """Scope one: the id (`x-...`) of the example the expert had open. Else None."""
    count: StrictInt | None = None
    """Scope new: how many examples to write, from 1 to MAX_GROWN. Else None. A whole number, and nothing that
    only reads like one: `true` would count as 1."""

    @model_validator(mode="after")
    def _fits_its_scope(self) -> Say:
        if self.scope == "new":
            if self.count is None or not 1 <= self.count <= MAX_GROWN:
                raise ValueError(f"An instruction for new examples has to say how many, from 1 to {MAX_GROWN}.")
            if self.target is not None:
                raise ValueError("An instruction for new examples names no example.")
        elif self.count is not None:
            raise ValueError("`count` is only for new examples.")
        elif not self.text:
            raise ValueError("An instruction needs its words.")
        return self


class Edit(Frozen):
    """Text the expert typed on one example. It replaces that example at once and counts as kept by the expert."""

    by: str
    """Chosen by the page. The same id is the same edit."""
    id: str
    """The id (`x-...`) of the example whose text the expert saw."""
    family: str | None = None
    """The family of that example, as the page saw it. When given, an id that now names another family is refused."""
    title: str
    input: str
    answer: str
    points: tuple[str, ...] = ()


class Changed(Frozen):
    """How the live example of a family came to be, when a landing made it."""

    by: str
    """`edit:<Edit.by>`, or the id of the instruction. POST /api/studio/undo takes it."""
    how: Literal["edited", "rewritten", "added", "restored"]
    say: str = ""
    """The expert's instruction, for "Changed from your words ...". Empty for an edit."""
    before: ExampleView | None = None
    """The text this one replaced. None for an added example."""
    undo: bool = False
    """Undo would bring `before` back now."""
    was_kept: bool = False
    """The expert had kept `before`, and a model wrote this text. So this one waits for a new check."""


class StreamRow(Frozen):
    """One example of the stream: the live member of its family."""

    id: str
    """The example id, `x-...`. Its items are `case:<id>` and `claim:<id>/a`."""
    family: str
    """Stays the same across edits and rewrites. The page tracks the open example by it."""
    example: ExampleView
    state: Literal["check", "kept", "out"]
    """check: in the set and the expert has not judged it. kept: the expert keeps it. out: not in the set."""
    why: str = ""
    """For `out`: who left it out and why, as one sentence."""
    working: tuple[str, ...] = ()
    """Ids of instructions that work on this example or wait for it."""
    changed: Changed | None = None


class SaidView(Frozen):
    """One instruction and what became of it."""

    id: str
    text: str
    scope: SayScope
    target: str | None = None
    count: int | None = None
    family: str | None = None
    state: SaidState
    say: str = ""
    """The model's one line, or the sentence that says why it failed."""
    done: int = 0
    of: int = 0
    changed: int = 0
    added: int = 0
    dropped: int = 0
    skipped: int = 0
    """Examples it did not touch because they changed while it ran."""
    unkept: int = 0
    """Examples the expert had kept whose text it changed. Each one waits for a new check."""
    left_out: int = 0
    """Examples it added that are left out of the set now, by a check or by the expert."""
    failed: int = 0
    """Model calls of a landed instruction that gave no usable answer. Each is a part of it that was not done."""
    undo: bool = False
    at: datetime
    ended: datetime | None = None
    """When it reached a state that is not queued or running. None while it waits or works."""


class StreamView(Frozen):
    """Everything the one-stream page shows about the set, apart from what the engine routes already give."""

    tag: str
    """Moves whenever anything below changes."""
    rows: tuple[StreamRow, ...]
    """Every family, in a stable order. A new example goes to the end."""
    said: tuple[SaidView, ...] = ()
    """The newest thirty instructions, oldest first."""
    offers: tuple[Say, ...] = ()
    """Notes from before the stream that no instruction has run yet. Their ids are `note-<seq>-<nth>`."""
    prefs: tuple[Pref, ...] = ()


class Undo(Frozen):
    id: str
    """`Changed.by`: an instruction id, or `edit:<by>`."""


class Landing(Frozen):
    """The answer to an edit, a land or an undo."""

    receipt: Receipt | None = None
    """The engine's receipt when the landing committed a change. None when there was nothing to land."""
    stream: StreamView

