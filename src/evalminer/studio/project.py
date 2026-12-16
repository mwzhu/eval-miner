"""The studio the server talks to: projects under one home folder, each an eval set with a plan, jobs and a workbench.

A project is a run folder. The studio makes two things for the engine: the run files of a revision, and a `Change`
that goes to the engine's own commit route. It never writes the log. `Project.offer` and a landing are the only
writers of run files, and neither makes a model call.

The stream (STREAM.md) lands an edit or the result of an instruction at once: `Project.edit`, `land` and `undo`
build the next revision and its one change, publish, and hand the change to `Commit`, which the server gives. That
is the route a change from the page takes, so a landing passes `admit` like any other change.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import re
import shlex
import threading
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

from evalminer.store import Store
from evalminer.studio import asks, jobs, said, sheet, store
from evalminer.studio.asks import MAX_NOTES
from evalminer.studio.model import (
    MAX_CHECKS,
    MAX_PREFS,
    PREF_CHARS,
    SAY_CHARS,
    Edit,
    Home,
    JobRequest,
    JobView,
    Landing,
    Lesson,
    ModelInfo,
    NewProject,
    NoteRef,
    Offer,
    Plan,
    Pref,
    PrefView,
    ProjectCard,
    Proposed,
    ProposalView,
    SaidState,
    SaidView,
    Say,
    StreamRow,
    StreamView,
    StudioView,
    Undo,
    Upload,
)
from evalminer.timeline import Frozen
from evalminer.workbench import core
from evalminer.workbench.model import (
    MAX_RULES,
    Change,
    Diff,
    Entry,
    Facet,
    Health,
    Pool,
    Receipt,
    Refusal,
    Rule,
    RuleView,
)
from evalminer.workbench.pool import load_pool
from evalminer.workbench.session import Workbench, open_workbench

NO_MODEL = "The app was started without a model command. Importing, reviewing and exporting work."
WHY_NOT = ('Start the app with a model command to draft plans, write examples and read notes, for example: '
           'evalminer studio --model-cmd "python -m evalminer.models.codex_cli"')
NEEDS_MODEL = ("plan", "generate", "revise")
EXCERPT_CHARS = 1500
SENTENCE_CHARS = 4000
PENDING = "A proposed version waits for you. Apply it or discard it first."
NOT_THE_PROPOSAL = "The proposed version comes with its own change. Apply the proposal as it is, or discard it."
NEWER = "A newer request was made after this one. Reload the page to see it."
WAITS = "This lesson would change nothing now. It waits until an example matches it."
KEPT = "You kept this example after the note, so it stays as it is."
NO_SET = "This eval set has no examples yet."
CHANGED = "This example changed while you typed. Your text is still here."
TAKEN = "Another example already has this text."
NOT_IN_SET = "This example is no longer in the set. Open an example and say it again."
MOVED = "This example was changed or judged while the model worked, so nothing was changed. Say it again."
ALL_MOVED = ("Every example this would change was changed or judged while the model worked, so nothing was changed. "
             "Say it again.")
UNCHECKED = ("An example of this change has no answer to a check that is in use now, so nothing was changed. "
             "Try again, or type the text yourself.")
LESSON_FIRST = "A lesson needs your decision first, so nothing was changed. Decide it on the Policy tab, then try again."
NOT_TAKEN = "The set did not take this change, so nothing was changed. Try again."
NOTHING_BACK = "Nothing of this can be taken back. Every example it changed was changed again since."
UNSURE = "The app could not confirm that this change was saved. Reload the page. If the change is not there, make it again."
LANDING_WAITS = "An earlier change of yours is still being saved. Try again in a moment."
EARLIER_TEXT = ("This is an earlier text of an example, so it cannot be judged. Open the example under Examples to judge "
                "the text it has now.")
NOT_A_LANDING = "The app could not tell this change from one of its own, so it was not saved. Make it again."
NO_SUCH = "There is no such instruction."
OTHER_EDIT = "This was already saved with other text, so it was not saved again. Type it again and save it."
OTHER_WORDS = "This was already sent with other words, so it was not sent again. Type it again and send it."
SAID_SHOWN = 30
"""The ended instructions the stream lists: the ones that ended last. One that waits or runs is always listed."""
OPEN: tuple[SaidState, ...] = ("queued", "running", "ready")
"""An instruction that has not ended: the model still works on it, or its result waits for the page to land it."""
AT_WORK: tuple[SaidState, ...] = ("queued", "running")
"""An instruction the model still owes a result. The stream always lists it."""

Commit = Callable[[Change], tuple[int, bytes]]
"""Sends a change to the engine's commit route, as the page would, and gives the status and the body of the answer.
The server supplies it, so the studio never commits."""
REFUSED = (404, 409, 422)
"""The answers of the commit route that say the log was not written. Any other answer but 200 leaves that open."""


class Problem(Exception):
    """A request the studio does not carry out. The message is one sentence for the person."""

    status = 409

    def __init__(self, say: str, status: int | None = None) -> None:
        super().__init__(say)
        self.say = say
        if status is not None:
            self.status = status


class Unsure(Exception):
    """The engine did not say whether it saved a landing's change. The message is one sentence for the person.

    Not a `Problem`: a refusal undoes the landing's revision, and this must not. The revision stays, the engine is
    opened again from its log, and the next request finishes the landing or finds it done.
    """

    say = UNSURE


class Busy(Problem):
    """Another job of this project is running."""


class NoModel(Problem):
    """The app was started without a model command."""


class Topic(Frozen):
    """studio/topic.json."""

    id: str
    name: str
    sentence: str
    created: datetime
    named: bool = True
    """The person chose the name. Else it is the start of the sentence, and a plan job gives a better one."""


class Working(Frozen):
    """studio/plan.json: the plan the next job uses. `rev` is the revision it was last taken from."""

    rev: int = -1
    job: str | None = None
    """The plan job whose draft it took last."""
    plan: Plan


class _Facts(Frozen):
    """What the engine says at one seq. Computed once per seq, because the page polls."""

    entries: tuple[Entry, ...]
    health: Health
    facets: tuple[Facet, ...]
    rules: tuple[RuleView, ...]


@dataclass(frozen=True)
class _Look:
    """The instructions of a project and where each stands, read once for one request."""

    current: store.Revision
    asked: tuple[said.Asked, ...]
    states: dict[str, SaidState]
    landed: dict[str, sheet.Landed]
    """Each landing the log reached that is not an undo, by its `by`."""
    undone: dict[str, sheet.Landed]
    """The `by` of each landing that was taken back -> the record of the undo."""
    waits: bool
    """A landing that a crash cut short waits to be finished."""


def _s(n: int, noun: str) -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


def _undone(record: sheet.Landed) -> str:
    """What an undo did, for the line of the instruction it took back."""
    said_ = [f"Taken back on {_s(len(record.swaps), 'example')}."]
    if record.skipped:
        said_.append(f"{_s(record.skipped, 'example')} changed since and {'stays' if record.skipped == 1 else 'stay'} "
                     f"as {'it is' if record.skipped == 1 else 'they are'}.")
    if record.kept:
        said_.append(f"{_s(record.kept, 'added example')} {'stays' if record.kept == 1 else 'stay'} as you judged "
                     f"{'it' if record.kept == 1 else 'them'}.")
    return " ".join(said_)


def _disagrees(pool: Pool, refused: Refusal) -> str | None:
    """Name the examples a new lesson disagrees with. The engine's sentence only counts them."""
    cards = dict.fromkeys(pool.items[key].card for key in refused.items if key in pool.items)
    titles = [pool.items[card].view.heading for card in cards if card in pool.items]
    if refused.reason != "born_contested" or not titles:
        return None
    named = ", ".join(f"“{title}”" for title in titles[:2])
    more = f" and {len(titles) - 2} more" if len(titles) > 2 else ""
    return (f"This lesson disagrees with what you decided on {named}{more}. "
            "To use it, discard this proposal, judge that again, then propose again.")


def _not_taken(reason: str | None, say: str | None) -> str:
    """Why the engine refused a landing, for the expert of the stream.

    A landing is refused while a lesson is contested before and after it. The engine's sentence for that speaks
    of rules and items, which are the words of a mined run. Any other refusal keeps the engine's own sentence.
    """
    return LESSON_FIRST if reason == "contested" else say or NOT_TAKEN


def _lower(text: str) -> str:
    return text[:1].lower() + text[1:]


def _label(cmd: str) -> str:
    try:
        tokens = shlex.split(cmd)
    except ValueError:
        tokens = cmd.split()
    return " ".join(Path(token).name if "/" in token else token for token in tokens)


class Project:
    def __init__(self, folder: Path, reviewer: str, model: ModelInfo, cmd: str | None, cache: Store, limit: float) -> None:
        self.id = folder.name
        self.lock = threading.RLock()
        """One request at a time per project. The server holds it for engine routes too, so it covers a reopen."""
        self._folder = folder
        self._reviewer = reviewer
        self._model = model
        self._topic = Topic.model_validate_json((folder / "studio" / "topic.json").read_bytes())
        self._jobs = jobs.Jobs(folder / "studio" / "jobs", cmd, cache, limit)
        self._said = said.Said(folder / "studio" / "said", cmd, cache, limit)
        self._engine: Workbench | None = None
        self._opened = 0
        self._revs: dict[int, store.Revision] = {}
        self._heads: dict[int, store.Head] = {}
        self._rows_at: tuple[int, int] | None = None
        self._rows_now: tuple[StreamRow, ...] = ()
        self._stored: list[store.Stored] | None = None
        self._plan_file: Working | None = None
        self._facts_at: tuple[int, int] | None = None
        self._facts_now: _Facts | None = None
        self._diff_at: tuple[int, int, str] | None = None
        self._diff_now: Diff | None = None
        self._replayed: tuple[core.State, dict[str, Pool]] | None = None
        saved = folder / "studio" / "plan.json"
        if saved.exists():
            self._plan_file = Working.model_validate_json(saved.read_bytes())
        self._reopen()

    # ------------------------------------------------------------ the engine

    @property
    def workbench(self) -> Workbench | None:
        """The engine, unchanged. None until the first set exists. A new object after every offer, so never keep it."""
        with self.lock:
            return self._wb

    @property
    def _wb(self) -> Workbench | None:
        """None means the project has no revision, and nothing else.

        A revision whose install failed left the engine closed. That is not a project without a set, so the install
        is tried again here, and every request fails as the install did until it works.
        """
        if self._engine is None and store.revisions(self._folder):
            self._reopen()
        return self._engine

    def _reopen(self) -> None:
        """Finish a revision copy that a crash cut short, then open the engine on the root files."""
        if self._engine is not None:
            self._engine.close()
            self._engine = None
        if store.install(self._folder) is not None:
            self._engine = open_workbench(self._folder, self._reviewer)
            self._opened += 1

    def _facts(self) -> _Facts:
        assert self._wb is not None
        at = (self._opened, self._wb.seq)
        if self._facts_at != at or self._facts_now is None:
            state = self._wb.state()
            self._facts_now = _Facts(entries=tuple(self._wb.history()), health=state.health,
                                     facets=state.facets["claim"], rules=self._wb.policy().rules)
            self._facts_at = at
        return self._facts_now

    def _head(self, n: int) -> store.Head:
        if n not in self._heads:
            self._heads[n] = store.read_head(self._folder, n)
        return self._heads[n]

    def _revision(self, n: int) -> store.Revision:
        if n not in self._revs:
            self._revs[n] = store.read_revision(self._folder, n)
        return self._revs[n]

    def _forget(self, n: int) -> None:
        self._revs.pop(n, None)
        self._heads.pop(n, None)

    def _split(self) -> tuple[store.Revision, store.Revision | None]:
        """The revision the log is on, and the one after it that the expert has not confirmed.

        Only these two are held with their rows. Every landing makes a revision, so the others are held as heads.
        """
        entries = self._facts().entries
        heads = [self._head(n) for n in store.revisions(self._folder)]
        rebased = next((e.change.rebase for e in reversed(entries) if e.change.rebase), None)
        on = rebased or (entries[0].fingerprint if entries else None)
        current = heads[-1] if on is None else next((h for h in heads if h.fingerprint == on), None)
        if current is None:
            raise RuntimeError("The log of this eval set names a version that its folder does not hold.")
        # With an empty log the engine starts from the newest run, so no revision can wait.
        later = [h for h in heads if h.n > current.n]
        wanted = {current.n, *(h.n for h in later[-1:])}
        for n in [n for n in self._revs if n not in wanted]:
            del self._revs[n]
        return self._revision(current.n), (self._revision(later[-1].n) if later else None)

    def _replay(self) -> tuple[core.State, Callable[[str], Pool]]:
        """The engine's state, folded from its log with the engine's own step. Only new entries are folded."""
        entries = self._facts().entries
        state, pools = self._replayed or (None, {})

        def lookup(name: str) -> Pool:
            if name not in pools:
                pools[name] = load_pool(self._folder, name)
            return pools[name]

        if not entries:
            # With an empty log the engine starts from the newest revision, so this state is never kept.
            return core.genesis(lookup(self._split()[0].fingerprint)), lookup
        if state is None:
            state = core.genesis(lookup(entries[0].fingerprint))
        for entry in entries[state.seq:]:
            state = core.step(lookup, state, entry)
        # Every landing brings a pool. Only the one the log is on is read again.
        for name in [name for name in pools if name != state.fingerprint]:
            del pools[name]
        self._replayed = (state, pools)
        return state, lookup

    # ------------------------------------------------------------ the plan

    def _save_working(self, working: Working) -> None:
        store.put(self._folder / "studio" / "plan.json", working.model_dump_json().encode())
        self._plan_file = working
        self._stored = None

    def _tags(self) -> tuple[str, ...]:
        """The tags of the plan. A set file is read against them, so a column that names one is that tag."""
        return tuple(axis.name for axis in self._plan_file.plan.axes) if self._plan_file else ()

    def _sync(self, seen: JobView | None = None) -> None:
        """Take what happened elsewhere: a plan a job drafted, or a revision the expert confirmed in the engine.

        `seen` is the job a view already read. A plan job that view read as running is left for the next read, so
        no view holds that job's plan and calls the job running. A write passes none and takes every plan that is
        on disk. It reads the running job first (`_settle`), so it knows whether another plan can still land.
        """
        working = self._plan_file
        if self._wb is None:
            for id in reversed(self._jobs.ids("plan")):
                if working is not None and working.job == id:
                    break
                if seen is not None and seen.id == id and seen.state == "running":
                    continue
                try:
                    draft = self._jobs.draft(id)
                except KeyError:
                    continue
                self._save_working(Working(job=id, plan=draft.plan))
                if draft.name and not self._topic.named:
                    # Only the name. The id is the project's address and its folder, so it stays.
                    self._topic = self._topic.model_copy(update={"name": draft.name})
                    store.put(self._folder / "studio" / "topic.json", self._topic.model_dump_json().encode())
                break
            return
        current, _ = self._split()
        if working is None or working.rev < current.n:
            self._save_working(Working(rev=current.n, job=working.job if working else None, plan=current.meta.plan))

    def _settle(self) -> str | None:
        """The id of the job that still works, read before the plan sync. Every write starts here.

        With no job at work the sync takes every plan a job wrote, and no job writes one before the write ends: a
        job starts only under this lock. With a job at work its plan can land at any moment, so a write that
        needs the plan to stand still refuses.
        """
        running = self._jobs.running()
        self._sync()
        return running

    def _files(self) -> list[store.Stored]:
        if self._stored is None:
            self._stored = [store.shown(one, self._tags()) for one in store.files(self._folder)]
        return self._stored

    def _passages(self) -> dict[str, str]:
        return sheet.passages([(s.view.id, s.text) for s in self._files() if s.view.role == "material"])

    # ------------------------------------------------------------ the read model

    def _job(self) -> JobView | None:
        view = self._jobs.view()
        if view is None or view.state != "ready" or not self._used(view.id):
            return view
        return view.model_copy(update={"state": "used"})

    def _used(self, job: str) -> bool:
        """The job's draft is in a revision the log reached."""
        if self._wb is None:
            return False
        current, _ = self._split()
        return any(self._head(n).meta.job == job for n in store.revisions(self._folder) if n <= current.n)

    def card(self) -> ProjectCard:
        with self.lock:
            return self._card(self._job())

    def _card(self, job: JobView | None) -> ProjectCard:
        with self.lock:
            if self._wb is None:
                self._sync(job)
                return ProjectCard(id=self.id, name=self._topic.name, sentence=self._topic.sentence, stage="setup",
                                   job=job.state if job else None)
            health = self._facts().health
            return ProjectCard(id=self.id, name=self._topic.name, sentence=self._topic.sentence, stage="open",
                               version=self._wb.version, examples=health.cases_in, trust=health.trust,
                               job=job.state if job else None)

    def _proposal(self) -> ProposalView | None:
        if self._wb is None:
            return None
        _, pending = self._split()
        if pending is None or pending.pending is None or pending.meta.landed:
            # A landing's change is committed in the request that made it. One that waits is finished by the next
            # write, and is nothing for the expert to confirm.
            return None
        waiting = pending.pending
        at = (self._opened, self._wb.seq, waiting.change.id)
        if self._diff_at != at or self._diff_now is None:
            self._diff_now, self._diff_at = self._wb.preview(waiting.change), at
        return ProposalView(job=waiting.job, parts=waiting.parts, accepted=waiting.accepted, unread=waiting.unread,
                            change=waiting.change, diff=self._diff_now)

    def view(self) -> StudioView:
        with self.lock:
            # The job is read once, first. A job read as ready has its draft on disk, so the sync finds its plan.
            # Read again later, a job that ended in between would show as ready with no plan, or as two states.
            job = self._job()
            self._sync(job)
            plan = self._plan_file.plan if self._plan_file else None
            rules: Sequence[RuleView] = ()
            unread: tuple[NoteRef, ...] = ()
            prefs: tuple[Pref, ...] = ()
            words: dict[str, str] = {}
            working, to_land, tag = 0, 0, ""
            if self._wb is not None:
                facts = self._facts()
                rules = facts.rules
                current = self._split()[0]
                titles = {row.id: row.title for row in current.rows}
                unread = tuple(note for note, _ in sheet.unread(
                    sheet.notes(facts.entries, titles), current.meta.read_through, current.meta.read_within))
                look = self._advance()
                prefs = self._prefs(look)
                words = {one.say.id: one.say.text for one in look.asked}
                working = sum(state in ("queued", "running") for state in look.states.values())
                to_land = sum(state == "ready" for state in look.states.values()) + look.waits
                tag = self._stream(look).tag
            files = tuple(s.view.model_copy(update={"used": self._file_used(s)}) for s in self._files())
            brief = sheet.brief(plan, rules, prefs) if plan else ()
            # The brief tells the newest preferences that fit. The page lists every one the model remembers.
            told = {line.source for line in brief}
            listed = tuple(PrefView(id=pref.id, say=pref.say, text=words[pref.id], told=f"pref:{pref.id}" in told)
                           for pref in prefs)
            return StudioView(project=self._card(job), model=self._model, files=files,
                              plan=plan, job=job, proposal=self._proposal(), notes_unread=len(unread),
                              notes=unread, brief=brief, prefs=listed,
                              working=working, to_land=to_land, stream=tag)

    # ------------------------------------------------------------ writes that are not a revision

    def add_file(self, upload: Upload) -> StudioView:
        """Cap, parse, guess roles. A set sent again with a mapping replaces the file."""
        with self.lock:
            try:
                # The stored view of a set file is never read as it is: `_files` reads it against the tags of the
                # day. So a file may arrive while a plan is being drafted.
                self._settle()
                store.add_file(self._folder, upload, self._tags())
            except store.BadFile as error:
                raise Problem(str(error), 422) from None
            self._stored = None
            return self.view()

    def _file_used(self, stored: store.Stored) -> bool:
        """The open set was made with this file: its rows are in a version, or it is material the examples can cite."""
        if self._wb is None:
            return False
        return stored.view.role == "material" or stored.digest in self._split()[0].meta.files

    def remove_file(self, file_id: str) -> StudioView:
        """Drop an uploaded file that no example was written from. A file the set or a waiting draft was made with stays."""
        with self.lock:
            running = self._settle()
            found = next((one for one in self._files() if one.view.id == file_id), None)
            if found is None:
                raise Problem("There is no such file in this eval set.", 404)
            job = self._job()
            if running is not None:
                raise Problem("The model is reading the files now. Stop the job or wait until it ends.")
            drafted = job is not None and job.kind != "plan" and job.state == "ready"
            if self._wb is None:
                if drafted:
                    raise Problem("The first set is already written with this file. Open the set, or start a new eval "
                                  "set without the file.")
            elif self._waits():
                raise Problem(PENDING)
            elif drafted:
                raise Problem("A draft made with the files as they were waits for you. Show the proposal, then apply "
                              "it or discard it first.")
            elif self._file_used(found):
                raise Problem("Examples in the set came from this file, so it stays. Leave those examples out instead.")
            store.remove_file(self._folder, file_id)
            self._stored = None
            return self.view()

    def _waits(self) -> bool:
        return self._wb is not None and self._split()[1] is not None

    def set_plan(self, plan: Plan) -> StudioView:
        """Store the plan the next job uses. Once the set is open, tags only grow and a waiting lesson can only go."""
        with self.lock:
            running = self._settle()
            problem = sheet.plan_problem(plan)
            if problem:
                raise Problem(problem, 422)
            if running is not None and self._jobs.given(running).kind == "plan":
                raise Problem("The model is drafting the plan now. Wait for it, or stop it.")
            working = self._plan_file
            if self._wb is None:
                if plan.checks or plan.waiting:
                    raise Problem("Checks and waiting lessons come from your notes. Leave them out of a new plan.", 422)
                self._save_working(Working(job=working.job if working else None, plan=plan))
                return self.view()
            assert working is not None
            if self._waits():
                raise Problem(PENDING)
            old = working.plan
            now = {axis.name: axis.values for axis in plan.axes}
            if any(axis.name not in now or not set(axis.values) <= set(now[axis.name]) for axis in old.axes):
                raise Problem("A tag or a value that examples carry cannot be removed. Leave those examples out "
                              "instead.", 422)
            if plan.checks != old.checks or not all(lesson in old.waiting for lesson in plan.waiting):
                raise Problem("Checks and waiting lessons come from your notes. You can only retire a waiting "
                              "lesson here.", 422)
            self._save_working(working.model_copy(update={"plan": plan}))
            return self.view()

    # ------------------------------------------------------------ jobs

    def _given(self, request: JobRequest) -> jobs.Given:
        kind = request.kind
        working = self._plan_file
        plan = working.plan if working else None
        now = datetime.now(UTC)
        stored = self._files()
        topic = self._topic
        if request.count is not None and not 1 <= request.count <= 400:
            raise Problem("Ask for 1 to 400 examples.", 422)
        if kind == "plan":
            if self._wb is not None:
                raise Problem("A plan is drafted before the first set exists. Change the plan on the page instead.")
            if not topic.sentence.strip() and not stored:
                raise Problem("Say what you want to evaluate, or add a file, before a plan is drafted.", 422)
            excerpts = []
            for one in stored:
                if one.view.role == "material":
                    excerpts.append(one.text[:EXCERPT_CHARS])
                else:
                    rows = store.examples(one, now, 0)[:10]
                    excerpts.append("\n".join(f"question: {r.input[:300]}\nanswer: {r.answer[:300]}" for r in rows))
            return jobs.Given(id=request.id, kind=kind, started=now, born=0, sentence=topic.sentence,
                              files=tuple(s.view for s in stored), excerpts=tuple(excerpts),
                              count=request.count or (plan.count if plan else 40))
        born, read_through, read_within, imported = 0, 0, None, ()
        waiting: list[tuple[NoteRef, bool]] = []
        state: dict[str, object] = {}
        if self._wb is not None:
            state["prefs"] = self._prefs(self._look())
            current, _ = self._split()
            facts = self._facts()
            titles = {row.id: row.title for row in current.rows}
            notes = sheet.notes(facts.entries, titles)
            said = {sheet.example_of(n.item): n.text for n, stands in notes if stands and n.item}
            born, imported = current.n + 1, current.meta.files
            read_through, read_within = current.meta.read_through, current.meta.read_within
            waiting = sheet.unread(notes, read_through, read_within)
            if plan is not None:
                plan = plan.model_copy(update={"checks": sheet.in_use(plan, [shown.rule for shown in facts.rules])})
            state |= {"rows": current.rows, "decided": sheet.judged(facts.entries), "said": said, "rules": facts.rules,
                      "facets": facts.facets}
        incoming, digests = [], []
        if kind in ("generate", "import"):
            for one in stored:
                if one.view.role == "set" and one.digest not in imported:
                    rows = store.examples(one, now, born, self._tags())
                    incoming.extend(rows)
                    digests.extend([one.digest] if rows else [])
        if kind == "import":
            if not incoming:
                raise Problem("There is no new eval set file to read. Add a file first.")
            task = topic.sentence.strip() or f"Answer questions about {topic.name}."
            plan = plan or Plan(task=task[:sheet.FIELD_CHARS])
        if kind == "generate" and plan is None:
            raise Problem("Draft a plan or write one before the examples are written.")
        if kind == "revise":
            if self._wb is None:
                raise Problem("There is no set to revise yet. Write the first examples.")
            if not waiting:
                raise Problem("There is no new note to read. Leave an example out and say why, or write a note for "
                              "the next version.")
            taken, read_through, read_within = sheet.batch(waiting, MAX_NOTES, self._wb.seq)
            state["notes"] = tuple(note for note, stands in taken if stands)
            state["replaced"] = tuple(note for note, stands in taken if not stands)
        assert plan is not None
        return jobs.Given(id=request.id, kind=kind, started=now, born=born, read_through=read_through,
                          read_within=read_within, sentence=topic.sentence, plan=plan, passages=self._passages(),
                          count=request.count or plan.count, incoming=tuple(incoming), set_files=tuple(digests), **state)

    def start(self, request: JobRequest) -> StudioView:
        """Freeze the job's input and return at once. The same id again is the same job. Raises Busy or NoModel."""
        with self.lock:
            running = self._settle()
            try:
                known = self._jobs.view(request.id)
            except ValueError as error:
                raise Problem(str(error), 422) from None
            if request.kind in NEEDS_MODEL and not self._model.connected:
                raise NoModel(NO_MODEL)
            if known is not None and known.kind != request.kind:
                raise Problem("This job id belongs to another job. Use a new id.")
            if known is not None and known.id != self._jobs.view().id:
                # The page shows the newest job only. An older one that ran again would work where nobody sees it.
                raise Problem(NEWER)
            if running is not None and running != request.id:
                raise Busy("The model is still working on the last request. Wait for it, or stop it.")
            if known is None and self._waits():
                raise Problem(PENDING)
            self._jobs.start(self._jobs.given(request.id) if known is not None else self._given(request))
            return self.view()

    def cancel(self, job: str) -> StudioView:
        with self.lock:
            try:
                found = self._jobs.cancel(job)
            except ValueError:
                found = None
            if found is None:
                raise KeyError(job)
            return self.view()

    # ------------------------------------------------------------ revisions

    def _stage(self, plan: Plan, rows: Sequence[sheet.Example], meta: store.Meta) -> tuple[store.Scratch, Pool]:
        """The revision's files in a scratch folder, and its pool. Nothing is visible until `publish`."""
        spec = sheet.spec_for(self.id, self._topic.sentence, plan)
        scratch = store.Scratch(self._folder, spec, meta, rows)
        try:
            return scratch, sheet.to_pool(spec, plan, rows, scratch.fingerprint, self._passages(), meta.history)
        except BaseException:
            scratch.discard()
            raise

    def _installed(self, n: int) -> None:
        self._forget(n)
        self._reopen()

    def _grown(self, plan: Plan, draft: sheet.Draft, new: Sequence[sheet.Example]) -> tuple[Plan, list[sheet.Example]]:
        """The plan with the tags of the accepted new rows, checked whole before any revision is published."""
        try:
            plan, rows = sheet.fit(plan, draft.plan, new)
        except sheet.Unfit as error:
            raise Problem(str(error)) from None
        problem = sheet.plan_problem(plan)
        if problem:
            raise Problem(problem)
        return plan, rows

    def _first(self, draft: sheet.Draft, accept: Collection[str]) -> None:
        """Revision 0. The expert has judged nothing yet, so there is no change to confirm."""
        working = self._plan_file
        rows = [sheet.settle(row, ()) for row in sheet.revise((), {}, draft, accept)]
        if not rows:
            raise Problem("The draft holds no example, so there is nothing to open. Run the job again.")
        plan, rows = self._grown((working.plan if working else draft.plan).model_copy(update={"checks": (), "waiting": ()}),
                                 draft, rows)
        meta = store.Meta(ids=tuple(row.id for row in rows), n=0, plan=plan, job=draft.job,
                          accepted=tuple(p.id for p in draft.parts if p.id in accept),
                          files=sheet.files_read(draft, accept))
        scratch, pool = self._stage(plan, rows, meta)
        try:
            scratch.publish(pool.model_dump_json())
        except BaseException:
            scratch.discard()
            raise
        self._installed(0)
        self._save_working(Working(rev=0, job=working.job if working else None, plan=plan))

    def _propose(self, draft: sheet.Draft, chosen: Collection[str]) -> None:
        """Build the next revision against the state as it is now, install it, and store the change to confirm."""
        assert self._wb is not None and self._plan_file is not None
        entries = self._facts().entries
        current, pending = self._split()
        working = self._plan_file
        was, now = (current.meta.read_through, current.meta.read_within), (draft.read_through, draft.read_within)
        behind = sheet.read_to(*now) <= sheet.read_to(*was)
        if draft.kind == "revise" and behind:
            raise Problem("These notes are already in a version. Start a new job to read the notes since then.")
        read = was if behind else now
        base = working.plan
        changed = sheet.redefined(base.checks, draft)
        if changed:
            raise Problem(f"The check “{changed}” changed after this draft was made, so its answers no longer fit. "
                          "Start a new job.")
        n = current.n + 1
        have = {row.id for row in current.rows}
        judged = sheet.judged(entries)
        rows = sheet.revise(current.rows, judged, draft, chosen)
        grown, new = self._grown(base, draft, [row.model_copy(update={"born": n}) for row in rows if row.id not in have])
        rows = (*(row for row in rows if row.id in have), *new)
        meta = store.Meta(ids=tuple(row.id for row in rows), n=n, plan=grown, job=draft.job,
                          accepted=tuple(p.id for p in draft.parts if p.id in chosen),
                          read_through=read[0], read_within=read[1], parent=current.fingerprint,
                          files=tuple(dict.fromkeys((*current.meta.files, *sheet.files_read(draft, chosen)))),
                          history=current.meta.history)
        stale = Problem("The set changed after this draft was made, so some examples have no answer to a check. "
                        "Start a new job.")
        if not entries:
            # With an empty log the engine starts from the newest run, so there is nothing to confirm.
            try:
                scratch, pool = self._stage(grown, tuple(sheet.settle(row, ()) for row in rows), meta)
            except sheet.Incomplete:
                raise stale from None
            try:
                scratch.publish(pool.model_dump_json())
            except BaseException:
                scratch.discard()
                raise
            self._installed(n)
            self._save_working(Working(rev=n, job=working.job, plan=grown))
            return

        state, lookup = self._replay()
        lessons = [p for p in draft.parts if p.kind == "lesson" and p.rule is not None]
        # The plan's own check stays: `redefined` made sure a proposed check of the same name asks the same question.
        checks = {c.name: c for c in sheet.in_use(base, state.rules)}
        checks |= {p.check.name: p.check for p in lessons if p.check and p.check.name not in checks}
        trial_plan = grown.model_copy(update={"checks": tuple(checks.values())})
        try:
            trial = sheet.to_pool(sheet.spec_for(self.id, self._topic.sentence, trial_plan), trial_plan,
                                  [sheet.settle(row, checks) for row in rows], "trial", self._passages(), meta.history)
        except sheet.Incomplete:
            raise stale from None

        def refusal(rules: Sequence[Rule]) -> Refusal | None:
            change = Change(id="studio-trial", base=state.seq, rebase="trial", add_rules=tuple(rules))
            return core.preview(lambda name: trial if name == "trial" else lookup(name), state, change).refused

        def check_of(rule: Rule) -> str | None:
            return next((t.facet for t in rule.when if t.facet in checks), None)

        active: list[Rule] = []
        waiting: list[Lesson] = []
        parts: list[Proposed] = []
        accepted: list[str] = []
        in_use = {check.name for check in sheet.in_use(base, state.rules)}
        for lesson in base.waiting:
            if any(sheet.covers(r, lesson.rule) for r in state.rules):
                continue
            if refusal([*active, lesson.rule]) is not None:
                waiting.append(lesson)
                continue
            active.append(lesson.rule)
            key = f"lesson-{lesson.rule.id}"
            name = check_of(lesson.rule)
            parts.append(Proposed(id=key, kind="lesson", notes=(lesson.note,), rule=lesson.rule, locked=True,
                                  check=checks[name] if name else None,
                                  say=f"A lesson that was waiting now applies: {_lower(sheet.sentence(lesson.rule))}."))
            accepted.append(key)
        for part in draft.parts:
            if part not in lessons:
                if part.kind == "fix" and part.before and judged.get(sheet.example_of(part.before.key)) == "in":
                    parts.append(part.model_copy(update={"problem": KEPT}))
                    continue
                parts.append(part)
                if part.id in chosen:
                    accepted.append(part.id)
                continue
            made, name = part.rule, part.check.name if part.check else None
            if any(sheet.covers(r, made) for r in (*state.rules, *active)) or any(w.rule.id == made.id for w in waiting):
                parts.append(part.model_copy(update={"problem": "Already a lesson."}))
                continue
            if name and name not in in_use and len(in_use) >= MAX_CHECKS:
                parts.append(part.model_copy(update={
                    "problem": f"At most {MAX_CHECKS} checks can be in use. Retire a lesson that uses a check first."}))
                continue
            if len(state.rules) + len(active) + len(waiting) >= MAX_RULES:
                parts.append(part.model_copy(update={
                    "problem": f"At most {MAX_RULES} lessons can be active or waiting. Retire one first."}))
                continue
            refused = refusal([*active, made])
            if refused is None:
                parts.append(part)
                if part.id in chosen:
                    active.append(made)
                    accepted.append(part.id)
                    in_use.update([name] if name else [])
            elif refused.reason != "no_effect":
                parts.append(part.model_copy(update={"problem": _disagrees(trial, refused) or refused.say}))
            else:
                # It waits whether or not its box is ticked: its note is read, so the lesson must not get lost.
                waiting.append(Lesson(rule=made, note=part.notes[0], born=n))
                in_use.update([name] if name else [])
                parts.append(part.model_copy(update={"say": f"A lesson for later: {_lower(sheet.sentence(made))}.",
                                                     "problem": WAITS, "waits": True}))

        used = sheet.checks_used([*state.rules, *active, *(w.rule for w in waiting)], checks)
        plan = grown.model_copy(update={"checks": tuple(c for c in checks.values() if c.name in used),
                                        "waiting": tuple(waiting)})
        problem = sheet.plan_problem(plan) or (f"At most {MAX_CHECKS} checks can be in use."
                                               if len(plan.checks) > MAX_CHECKS else None)
        if problem:
            raise Problem(problem)
        settled = tuple(sheet.settle(row, used) for row in rows)
        rows = tuple(row if row.id in have or row.id in judged else
                     sheet.hold(row, trial.items[sheet.answer_key(row.id)], [w.rule for w in waiting], [*state.rules, *active])
                     for row in settled)
        held = {sheet.case_key(row.id) for row, was in zip(rows, settled) if row.status != was.status}
        try:
            scratch, pool = self._stage(plan, rows, meta.model_copy(update={"plan": plan, "accepted": tuple(accepted)}))
        except sheet.Incomplete:
            raise stale from None
        try:
            broken = sheet.broken_carry(lookup(state.fingerprint), pool, state.judgements.keys())
            if broken:
                raise Problem(f"This draft would change {_s(len(broken), 'item')} you judged, so nothing was "
                              "installed. Start a new job.")
            name = hashlib.sha256(json.dumps([scratch.fingerprint, state.seq, [r.id for r in active]]).encode())
            change = Change(id=f"studio-{name.hexdigest()[:16]}", base=state.seq, rebase=scratch.fingerprint,
                            add_rules=tuple(active))
            diff = core.preview(lambda fp: pool if fp == scratch.fingerprint else lookup(fp), state, change)
            before = lookup(state.fingerprint)
            said = tuple(_counted(p, diff, pool, before, state.judgements) if p.rule in active and not diff.refused else p
                         for p in parts)
            said = tuple(_holding(p, held) if p.id in accepted else p for p in said)
            told = store.Pending(job=draft.job, parts=said, accepted=tuple(accepted), unread=draft.unread, change=change)
            if pending is not None and pending.fingerprint == scratch.fingerprint:
                # The same revision again: only the change to confirm can differ, when a judgement came between.
                scratch.discard()
                store.set_pending(self._folder, n, told)
                self._forget(n)
                return
            try:
                scratch.publish(pool.model_dump_json(), told, replace=True)
            except store.Held as error:
                raise self._unsure() from error
        except BaseException:
            scratch.discard()
            raise
        self._installed(n)

    def offer(self, offer: Offer) -> StudioView:
        """Turn a draft into a revision against the state as it is now, install it, reopen the workbench, preview the change.

        The only method that writes run files. No model call. The same offer twice gives the same change id.
        """
        with self.lock:
            running = self._settle()
            try:
                known = self._jobs.view(offer.job)
            except ValueError:
                known = None
            if known is None:
                raise KeyError(offer.job)
            if known.kind == "plan":
                raise Problem("A plan needs no confirmation. It is already on the page.")
            if self._used(offer.job):
                return self.view()
            try:
                draft = self._jobs.draft(offer.job)
            except KeyError:
                raise Problem("That job has no finished result to show. Wait for it, or start it again.") from None
            if offer.parts != ():
                # A result is applied against the files it was made from, and never while another job still writes.
                if running is not None:
                    raise Busy("The model is still working on the last request. Wait for it, or stop it.")
                if self._wb is not None and self._unlanded() is not None:
                    # A proposal would take the place of the landing's revision, and the text the expert typed with it.
                    raise Problem(LANDING_WAITS)
                given, now = self._jobs.given(offer.job), self._passages()
                cited = {source for row in draft.rows for source in row.sources if source in given.passages}
                if (not set(given.set_files) <= {one.digest for one in self._files() if one.view.role == "set"}
                        or any(now.get(source) != given.passages[source] for source in cited)):
                    raise Problem("A file this result was made from was removed or changed. Start a new job.")
            ids = {part.id for part in draft.parts}
            waiting = {f"lesson-{w.rule.id}" for w in self._plan_file.plan.waiting} if self._plan_file else set()
            if offer.parts is not None and not set(offer.parts) <= ids | waiting:
                raise Problem("Choose parts of this proposal.", 422)
            chosen = ids if offer.parts is None else set(offer.parts) & ids
            if offer.parts == ():
                if self._wb is not None:
                    _, pending = self._split()
                    if pending is not None and pending.meta.job == offer.job:
                        self._drop(pending.n)
                self._jobs.discard(offer.job)
            elif self._wb is None:
                self._first(draft, chosen)
            else:
                self._propose(draft, chosen)
            return self.view()

    # ------------------------------------------------------------ the stream: what it shows

    def _look(self) -> _Look:
        """Every instruction and where it stands. Landed and undone come from the revisions the log reached."""
        current = self._split()[0]
        records = [one for n in store.revisions(self._folder) if n <= current.n for one in self._head(n).meta.landed]
        landed = {one.by: one for one in records if one.undoes is None}
        undone = {one.undoes: one for one in records if one.undoes is not None}
        asked = tuple(self._said.all())
        states: dict[str, SaidState] = {}
        for one in asked:
            id = one.say.id
            phase = self._said.phase(id)
            if id in undone:
                states[id] = "undone"
            elif id in landed:
                states[id] = "landed"
            elif phase == "ready":
                draft = self._said.draft(id)
                states[id] = "ready" if draft is not None and (draft.rows or draft.dropped) else "answered"
            else:
                # An instruction a crash cut short runs again when its turn comes, so it waits like a queued one.
                states[id] = "queued" if phase == "interrupted" else phase
        return _Look(current=current, asked=asked, states=states, landed=landed, undone=undone,
                     waits=self._unlanded() is not None)

    def _rows(self, look: _Look) -> tuple[StreamRow, ...]:
        """The stream's rows without the marks of the instructions at work. Computed once per change of the log."""
        assert self._wb is not None
        at = (self._opened, self._wb.seq)
        if self._rows_at != at:
            facts = self._facts()
            state, lookup = self._replay()
            pool = lookup(state.fingerprint)
            current = look.current
            records = [one for n in store.revisions(self._folder) if n <= current.n for one in self._head(n).meta.landed]
            words = {one.say.id: one.say.text for one in look.asked}
            self._rows_now = sheet.stream_rows(
                current.rows, current.meta.history, sheet.calls(facts.entries), records,
                lambda key: core.decide(pool, state, key), {shown.rule.id: shown.say for shown in facts.rules}, words, {})
            self._rows_at = at
        return self._rows_now

    def _prefs(self, look: _Look) -> tuple[Pref, ...]:
        """The preferences the model is told, oldest first: what an instruction that stands asked it to remember."""
        prefs = []
        for one in look.asked:
            id = one.say.id
            if look.states[id] in ("landed", "answered") and not self._said.forgotten(id):
                draft = self._said.draft(id)
                if draft is not None and draft.remember:
                    prefs.append(Pref(id=id, say=draft.remember[:PREF_CHARS]))
        return tuple(prefs[-MAX_PREFS:])

    def _offers(self, look: _Look) -> tuple[Say, ...]:
        """The notes from before the stream that no instruction has run and the expert has not dismissed."""
        current = look.current
        by_id = {row.id: row for row in current.rows}
        now = sheet.live(current.rows, current.meta.history)
        notes = sheet.notes(self._facts().entries, {row.id: row.title for row in current.rows})
        offers = []
        for note, stands in sheet.unread(notes, current.meta.read_through, current.meta.read_within):
            id = f"note-{note.seq}-{note.nth}"
            if not stands or self._said.exists(id):
                continue
            text = note.text.strip()[:SAY_CHARS]
            if note.item is None:
                offers.append(Say(id=id, text=text, scope="all"))
                continue
            about = by_id.get(sheet.example_of(note.item))
            shown = now.get(about.family) if about is not None else None
            if shown is not None:
                offers.append(Say(id=id, text=text, scope="one", target=shown.id))
        return tuple(offers)

    def _stream(self, look: _Look | None = None) -> StreamView:
        if self._wb is None:
            return StreamView(tag="", rows=())
        look = look or self._look()
        rows = self._rows(look)
        current = look.current
        now = sheet.live(current.rows, current.meta.history)
        judged = sheet.calls(self._facts().entries)
        held = {row.id for row in current.rows}
        shown = {row.family: row.state for row in rows}
        working: dict[str, list[str]] = {}
        views = []
        for one in look.asked:
            id = one.say.id
            state = look.states[id]
            done, of, at_work = self._said.progress(id) if state == "running" else (0, 0, frozenset())
            if state in OPEN and one.family is not None:
                working.setdefault(one.family, []).append(id)
            for row in rows if at_work else ():
                if row.id in at_work:
                    working.setdefault(row.family, []).append(id)
            record, draft = look.landed.get(id), self._said.draft(id)
            say = self._said.error(id) if state == "failed" else draft.summary if draft is not None else ""
            if state == "undone":
                say = _undone(look.undone[id])
            swaps = record.swaps if record is not None else ()
            views.append(SaidView(
                id=id, text=one.say.text, scope=one.say.scope, target=one.say.target, count=one.say.count, family=one.family,
                state=state,
                say=say, done=done, of=of, changed=sum(swap.how in ("rewritten", "restored", "edited") for swap in swaps),
                added=sum(swap.how == "added" for swap in swaps), dropped=sum(swap.how == "dropped" for swap in swaps),
                left_out=sum(swap.how == "added" and shown.get(swap.family) == "out" for swap in swaps),
                skipped=record.skipped if record is not None else 0,
                unkept=sum(sheet.still_unkept(swap, now.get(swap.family), shown.get(swap.family, "out"))
                           for swap in swaps),
                failed=draft.failed_asks if state == "landed" and draft is not None else 0, at=one.at,
                ended=self._said.ended(id),
                undo=state == "landed" and any(sheet.can_undo(swap, now.get(swap.family), judged, held) for swap in swaps)))
        marked = tuple(row.model_copy(update={"working": tuple(working[row.family])}) if row.family in working else row
                       for row in rows)
        # A stable sort, so a tie stays in the order sent. One with no time of its end ended as it was sent.
        ended = sorted((one for one in views if one.state not in AT_WORK), key=lambda one: one.ended or one.at)
        newest = {one.id for one in ended[-SAID_SHOWN:]}
        view = StreamView(tag="", rows=marked, said=tuple(one for one in views if one.state in AT_WORK or one.id in newest),
                          offers=self._offers(look), prefs=self._prefs(look))
        return view.model_copy(update={"tag": hashlib.sha256(view.model_dump_json().encode()).hexdigest()[:16]})

    def stream(self) -> StreamView:
        with self.lock:
            return self._stream(self._advance() if self._wb is not None else None)

    # ------------------------------------------------------------ the stream: instructions

    def _instruction(self, asked: said.Asked, look: _Look) -> jobs.Given | None:
        """The frozen input of an instruction, against the set as it is now. None when its example is gone."""
        assert self._plan_file is not None
        current, facts = look.current, self._facts()
        shown = {row.id: row for row in self._rows(look)}
        now = sheet.live(current.rows, current.meta.history)
        if asked.family is not None:
            if asked.family not in now:
                return None
            chosen = [now[asked.family]]
        else:
            chosen = list(now.values())
        # The expert's tag corrections are in the judgements, so the model is shown the tags the stream shows.
        rows = tuple(row.model_copy(update={"tags": shown[row.id].example.tags}) for row in chosen)
        plan = self._plan_file.plan
        plan = plan.model_copy(update={"checks": sheet.in_use(plan, [rule.rule for rule in facts.rules])})
        return jobs.Given(
            id=asked.say.id, kind=sheet.INSTRUCT, started=datetime.now(UTC), born=current.n + 1, sentence=self._topic.sentence,
            plan=plan, rows=rows, decided=sheet.judged(facts.entries), rules=facts.rules, facets=facts.facets,
            passages=self._passages() if asked.family is None else {}, prefs=self._prefs(look), instruction=asked.say,
            states={row.id: shown[row.id].state for row in rows}, taken={row.id: row.family for row in current.rows},
            seen=self._wb.seq)

    def _advance(self) -> _Look:
        """Start every instruction whose turn has come, and look again. Every read and every write of the stream calls it.

        An instruction about one example waits for the earlier ones on the same example, so the second works on
        the text the first produced. An instruction for the whole set waits until no other one is open. While it
        runs, one about a single example still starts at once.
        """
        look = self._look()
        if not self._model.connected:
            return look
        moved = False
        waiting = [one for one in look.asked if look.states[one.say.id] in OPEN]
        started = {one.say.id for one in waiting if self._said.phase(one.say.id) in ("running", "ready")}
        for one in waiting:
            id = one.say.id
            if id in started:
                continue
            others = [other for other in waiting if other.n < one.n or (other is not one and other.say.id in started)]
            if any(other.family == one.family for other in others if other.n < one.n) if one.family is not None else others:
                continue
            # Read again: its run may have ended since the look. A start would run an ended instruction once more.
            phase = self._said.phase(id)
            if phase == "interrupted":
                self._said.start(self._said.given(id))
            elif phase == "queued":
                given = self._instruction(one, look)
                if given is None:
                    self._said.refuse(id, NOT_IN_SET)
                    moved = True
                    continue
                self._said.start(given)
            else:
                moved = True
                continue
            started.add(id)
            moved = True
        return self._look() if moved else look

    def say(self, say: Say, commit: Commit) -> StreamView:
        """Take an instruction and return at once. The same id again is the same instruction. Raises NoModel."""
        with self.lock:
            if not self._model.connected:
                raise NoModel(NO_MODEL)
            self._begin(commit)
            try:
                known, taken = self._said.asked(say.id), self._said.exists(say.id)
            except ValueError as error:
                raise Problem(str(error), 422) from None
            if known is None and taken:
                raise Problem("You dismissed this note. Type it into the box to run it.")
            if known is not None and known.say != say:
                raise Problem(OTHER_WORDS)
            if known is None:
                family = None
                if say.scope == "one":
                    current = self._split()[0]
                    family = next((row.family for row in current.rows if row.id == say.target), None)
                    if family is None:
                        raise Problem(NOT_IN_SET)
                self._said.add(say, family, datetime.now(UTC))
            return self._stream(self._advance())

    def stop(self, id: str) -> StreamView:
        """Stop an instruction that waits or runs. On the id of an offer, turn the offer down."""
        with self.lock:
            if self._wb is None:
                raise Problem(NO_SET, 404)
            try:
                known, taken = self._said.asked(id), self._said.exists(id)
            except ValueError:
                raise Problem(NO_SUCH, 404) from None
            if known is not None:
                if self._said.phase(id) in said.UNFINISHED:
                    self._said.stop(id)
            elif any(offer.id == id for offer in self._offers(self._look())):
                self._said.dismiss(id)
            elif not taken:
                raise Problem(NO_SUCH, 404)
            return self._stream(self._advance())

    def forget(self, id: str) -> StreamView:
        """Stop telling the model the preference this instruction left."""
        with self.lock:
            try:
                known = self._said.asked(id)
            except ValueError:
                known = None
            if self._wb is None or known is None:
                raise Problem(NO_SUCH, 404)
            self._said.forget(id)
            return self._stream()

    # ------------------------------------------------------------ the stream: landings

    def _send(self, commit: Commit, change: Change) -> Receipt:
        """Raises Problem when the engine refused the change, and Unsure when nobody can say whether it was saved.

        A Problem is what the engine answered. It does not prove that the log lacks the line, so `_drop` asks the log.
        """
        try:
            status, answer = commit(change)
        except Problem:
            raise
        except Exception as error:
            raise self._unsure() from error
        if status == 200:
            return Receipt.model_validate_json(answer)
        if status in REFUSED:
            refused = json.loads(answer)
            raise Problem(_not_taken(refused.get("reason"), refused.get("say")))
        raise self._unsure()

    def _unsure(self) -> Unsure:
        # The engine takes no more changes after a write it could not finish. A new one reads the log as it is.
        if self._engine is not None:
            self._engine.close()
            self._engine = None
        return Unsure(UNSURE)

    def _drop(self, n: int) -> None:
        """Delete a revision the log does not name, and open the engine on what is left.

        `store.drop_revision` asks the log on disk first. When the log names the revision its change was saved
        after all, whatever the engine answered. Then nothing is deleted, and the request ends as one whose answer
        nobody could read: the next request opens the engine from its log and finds the change there.
        """
        try:
            store.drop_revision(self._folder, n)
        except store.Held as error:
            raise self._unsure() from error
        self._installed(n)

    def answered(self, status: int | None) -> None:
        """The status the engine gave a commit that came from the page, or None when it raised.

        When that is neither a save nor the refusal of a change, the engine's history can lack a line that its log
        holds. So the engine is closed, and the next request reads the log again. A 404 and a 422 count: the engine
        gives them for a request it cannot read, and also for an error that came after it wrote the line.
        """
        with self.lock:
            if status not in (200, 409):
                self._unsure()

    def _unlanded(self) -> store.Revision | None:
        """The revision of a landing whose change the log does not hold: a crash came between its install and its commit.

        A landing is told by its record, never by a job id, so no job of the old flow can be taken for one.
        """
        current, later = self._split()
        # With an empty log the newest revision is the set at once, so only its judgements can be missing.
        made = later if later is not None or self._facts().entries else current
        return made if made is not None and made.meta.landed and made.pending is not None else None

    def _finish(self, commit: Commit) -> Receipt | None:
        """Commit the change of a landing that waits. None when none waits, or when the engine refused it.

        `admit` lets no other change in while one waits, so the log has not moved and the change still fits. A
        refusal drops the revision, as a refusal inside the landing's own request does: the engine refuses a
        change whose base the log has left. On `Unsure` everything stays, and the next request tries again. A
        refusal of a change that the log holds after all ends as `Unsure` (`_drop`).
        """
        made = self._unlanded()
        if made is None:
            return None
        assert made.pending is not None
        try:
            return self._send(commit, made.pending.change)
        except Problem:
            self._drop(made.n)
            return None

    def _begin(self, commit: Commit) -> Receipt | None:
        """What every write of the stream does first: nothing may wait between the log and the newest revision.

        A landing that a crash cut short after its revision was installed is finished, and its receipt is
        returned. A proposal of the old flow that still waits is discarded the way the expert would discard it.
        Its notes were never read, so they are offers again.
        """
        self._settle()
        if self._wb is None:
            raise Problem(NO_SET)
        receipt = self._finish(commit)
        later = self._split()[1]
        if later is not None:
            self._drop(later.n)
            if later.pending is not None:
                self._jobs.discard(later.pending.job)
        return receipt

    def _made(self, by: str) -> tuple[store.Head, sheet.Landed] | None:
        """The revision the log reached in which `by` landed, and its record there. None when `by` has not landed."""
        current = self._split()[0]
        for n in reversed([n for n in store.revisions(self._folder) if n <= current.n]):
            head = self._head(n)
            for one in head.meta.landed:
                if one.by == by:
                    return head, one
        return None

    def _receipt(self, head: store.Head, commit: Commit) -> Receipt | None:
        """The receipt of a landing the set already holds.

        A resend must give one revision and one record (invariant I). The engine answers a change it holds with
        the first receipt, and a landing that told the engine nothing has none.
        """
        entries = self._facts().entries
        sent = head.pending is not None and any(entry.change.id == head.pending.change.id for entry in entries)
        return self._send(commit, head.pending.change) if sent else None

    def _publish(
        self, rows: Sequence[sheet.Example], history: Sequence[str], landed: Sequence[sheet.Landed], commit: Commit,
    ) -> Receipt | None:
        """One landing: the next revision and its one change, published and committed inside this request.

        Everything that can refuse it is asked before the revision is published: the carry of every judged item
        (invariant C) and the engine's own preview. So a refusal leaves no file behind.
        """
        assert self._wb is not None and self._plan_file is not None
        current, entries = self._split()[0], self._facts().entries
        state, lookup = self._replay()
        base = self._plan_file.plan
        waiting = [lesson.rule for lesson in base.waiting]
        used = sheet.checks_used([*state.rules, *waiting], {check.name for check in base.checks})
        plan = base.model_copy(update={"checks": tuple(check for check in base.checks if check.name in used)})
        rows = [sheet.settle(row, used) for row in rows]
        fresh = {swap.new for one in landed if not one.typed and one.undoes is None for swap in one.swaps
                 if swap.how in ("rewritten", "added")}
        try:
            if waiting and fresh:
                # Invariant L of DESIGN.md: a lesson that waits holds its first match out. The expert's own text is theirs.
                trial = sheet.to_pool(sheet.spec_for(self.id, self._topic.sentence, plan), plan, rows, "trial",
                                      history=history)
                rows = [sheet.hold(row, trial.items[sheet.answer_key(row.id)], waiting, state.rules) if row.id in fresh
                        else row for row in rows]
            n = current.n + 1
            meta = store.Meta(ids=tuple(row.id for row in rows), n=n, plan=plan, read_through=current.meta.read_through,
                              read_within=current.meta.read_within, parent=current.fingerprint, files=current.meta.files,
                              landed=tuple(landed), history=tuple(history))
            scratch, pool = self._stage(plan, rows, meta)
        except sheet.Incomplete:
            raise Problem(UNCHECKED) from None
        try:
            broken = sheet.broken_carry(lookup(state.fingerprint), pool, state.judgements.keys())
            if broken:
                examples = len({sheet.example_of(key) for key in broken})
                raise Problem(f"This would change {_s(examples, 'example')} you judged, so nothing was changed. Try again.")
            # With an empty log the engine starts from the newest revision, so the change names no revision.
            change = sheet.landing_change(state.seq, scratch.fingerprint if entries else None, landed, sheet.calls(entries))
            if change is not None and entries:
                refused = core.preview(lambda name: pool if name == scratch.fingerprint else lookup(name), state, change).refused
                if refused is not None:
                    raise Problem(_not_taken(refused.reason, refused.say))
            scratch.publish(pool.model_dump_json(), store.Pending(job=store.LAND, change=change) if change else None)
        except BaseException:
            scratch.discard()
            raise
        self._installed(n)
        if change is None:
            return None
        try:
            return self._send(commit, change)
        except Problem:
            self._drop(n)
            raise

    def _land(
        self, results: Sequence[sheet.Result], commit: Commit, busy: Collection[str] = (),
    ) -> tuple[Receipt | None, set[str]]:
        """Land these results as one revision. Returns the receipt and the `by` of each result that changed the set."""
        current = self._split()[0]
        # Ascending, so each family ends on the newest revision in which a landing changed it.
        touched = {swap.family: n for n in store.revisions(self._folder)
                   for one in self._head(n).meta.landed for swap in one.swaps}
        rows, history, landed = sheet.land(current.rows, current.meta.history, sheet.calls(self._facts().entries),
                                           results, busy, touched)
        landed = tuple(one for one in landed if one.swaps)
        if not landed:
            return None, set()
        return self._publish(rows, history, landed, commit), {one.by for one in landed}

    def edit(self, edit: Edit, commit: Commit) -> Landing:
        """Put text the expert typed in the place of an example, at once. The same `by` again is the same edit."""
        with self.lock:
            title, text, answer = edit.title.strip(), edit.input.strip(), edit.answer.strip()
            points = tuple(point.strip() for point in edit.points if point.strip())
            problem = asks.edit_problem(title, text, answer, points)
            if problem is None and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", edit.by):
                problem = "Choose an id of letters, digits, - and _."
            if problem:
                raise Problem(problem, 422)
            self._begin(commit)
            by = f"edit:{edit.by}"
            made = self._made(by)
            if made is not None:
                head, record = made
                swap = record.swaps[0]
                typed = next((one for one in store.read_revision(self._folder, head.n).rows if one.id == swap.new), None)
                same = typed is not None and (typed.title, typed.input, typed.answer, typed.points) == (title, text, answer, points)
                if not same or swap.old != edit.id or edit.family not in (None, swap.family):
                    raise Problem(OTHER_EDIT)
                return Landing(receipt=self._receipt(head, commit), stream=self._stream())
            look = self._look()
            current = look.current
            now = sheet.live(current.rows, current.meta.history)
            row = next((one for one in now.values() if one.id == edit.id), None)
            # The id alone does not name the example: typed text takes the id an example that left the set had.
            if row is None or (edit.family is not None and row.family != edit.family):
                raise Problem(CHANGED)
            problem = asks.too_long(row, title, text, answer, points)
            if problem:
                raise Problem(problem, 422)
            if (title, text, answer, points) == (row.title, row.input, row.answer, row.points):
                return Landing(stream=self._stream(look))
            if any(one.id != row.id and (one.input, one.answer, one.points) == (text, answer, points) for one in now.values()):
                raise Problem(TAKEN)
            assert self._plan_file is not None
            tags = next(shown.example.tags for shown in self._rows(look) if shown.id == row.id)
            checks = sheet.in_use(self._plan_file.plan, [rule.rule for rule in self._facts().rules])
            new = sheet.edited(row, title, text, answer, points, tags=tags, checks=[check.name for check in checks],
                               taken={one.id for one in current.rows}, born=current.n + 1, at=datetime.now(UTC))
            receipt, landed = self._land([sheet.Result(by=by, typed=True, family=row.family, rows=(new,))], commit)
            if not landed:
                raise Problem(CHANGED)
            return Landing(receipt=receipt, stream=self._stream(self._advance()))

    def land(self, commit: Commit) -> Landing:
        """Land the result of every instruction that is ready, oldest first, as one revision.

        The engine may refuse the change. Then the results land one by one, so only the one it refuses fails, with
        the engine's sentence. A result that changes nothing any more fails too, and says why.
        """
        with self.lock:
            receipt = self._begin(commit)
            look = self._look()
            ready = [one for one in look.asked if look.states[one.say.id] == "ready"]
            # A result for the whole set leaves a family that an instruction about that one example still has.
            busy = {one.family for one in look.asked if one.family is not None and look.states[one.say.id] in OPEN}
            born = look.current.n + 1
            results = []
            for one in ready:
                draft = self._said.draft(one.say.id)
                assert draft is not None
                results.append(sheet.Result(
                    by=one.say.id, family=one.family, every=draft.every, text=one.say.text, dropped=draft.dropped,
                    saw=draft.saw, rows=tuple(row.model_copy(update={"born": born}) for row in draft.rows)))
            groups = [results]
            landed: set[str] = set()
            refused: dict[str, str] = {}
            while groups:
                group = groups.pop(0)
                try:
                    got, took = self._land(group, commit, busy)
                except Problem as error:
                    if len(group) > 1:
                        groups = [[result] for result in group] + groups
                    else:
                        refused[group[0].by] = error.say
                    continue
                receipt = got or receipt
                landed |= took
            for one in ready:
                id = one.say.id
                if id in refused:
                    self._said.refuse(id, refused[id])
                elif id not in landed:
                    self._said.refuse(id, MOVED if one.family is not None else ALL_MOVED)
            return Landing(receipt=receipt, stream=self._stream(self._advance()))

    def undo(self, undo: Undo, commit: Commit) -> Landing:
        """Take back one landing: an edit, or everything an instruction changed. The same id again changes nothing more."""
        with self.lock:
            self._begin(commit)
            made = self._made(f"undo:{undo.id}")
            if made is not None:
                return Landing(receipt=self._receipt(made[0], commit), stream=self._stream())
            look = self._look()
            record = look.landed.get(undo.id)
            if record is None:
                raise Problem("There is no such change to take back.", 404)
            current, entries = look.current, self._facts().entries
            rows, history, back = sheet.take_back(current.rows, current.meta.history, sheet.calls(entries), record,
                                                  sheet.by_landing(entries))
            if not back.swaps:
                raise Problem(NOTHING_BACK)
            receipt = self._publish(rows, history, (back,), commit)
            return Landing(receipt=receipt, stream=self._stream(self._advance()))

    def admit(self, body: bytes, commit: Commit) -> None:
        """Called before the engine takes a commit, from the page or from a landing. Raises Problem for one it may not take.

        A change the log holds passes, so a retry gets its receipt. A body that is no change is the engine's to
        refuse. Else:

        - A change that moves the log to another revision must be the one that revision came with. The engine
          applies a bare rebase, and that would drop the lessons a proposal locked into its change.
        - An id that starts with `sheet.LANDING` is a landing's, so `sheet.notes` can tell a landing by it.
        - A landing that a crash cut short is finished first, through `commit`. The log has moved then, so the
          engine refuses the change that came in as it refuses any change made on an older state.
        - A judgement on a text that is not live is refused. It would put that text back beside the live one.
        """
        try:
            change = Change.model_validate_json(body)
        except ValueError:
            return
        with self.lock:
            if self._wb is None or any(e.change == change for e in self._facts().entries):
                return
            made = self._unlanded()
            if made is not None and made.pending is not None and made.pending.change == change:
                return
            if change.rebase is not None:
                _, pending = self._split()
                if pending is None or pending.pending is None:
                    raise Problem("There is no proposed version to apply.")
                if pending.pending.change != change:
                    raise Problem(NOT_THE_PROPOSAL)
                return
            if change.id.startswith(sheet.LANDING):
                raise Problem(NOT_A_LANDING)
            if made is not None:
                self._finish(commit)
            current = self._split()[0]
            hidden = sheet.not_live(current.rows, current.meta.history)
            if any(sheet.example_of(j.item) in hidden for j in change.judgements):
                raise Problem(EARLIER_TEXT)

    def close(self) -> None:
        with self.lock:
            self._jobs.close()
            self._said.close()
            if self._engine is not None:
                self._engine.close()
                self._engine = None


def _holding(part: Proposed, held: Collection[str]) -> Proposed:
    """A part's sentence with how many of its examples a waiting lesson holds out."""
    count = sum(example.key in held for example in part.after)
    return part.model_copy(update={"say": f"{part.say} A lesson that waits holds {count} out."}) if count else part


def _counted(part: Proposed, diff: Diff, pool: Pool, old: Pool, judged: Collection[str]) -> Proposed:
    """A lesson's sentence with what it does to the new pool, and what the engine's preview says of the judgements."""
    rule = part.rule
    assert rule is not None
    hit = [item for item in pool.items.values() if item.mined == "in" and item.key not in judged
           and sheet.applies(rule, item)]
    if rule.effect == "edit":
        changed = sum(any(item.facets.get(name) != value for name, value in rule.edits.items()) for item in hit)
        effect = f"{_s(changed, 'answer')} {'changes' if changed == 1 else 'change'}."
    else:
        leaving = {flip.key for flip in diff.flips if flip.ships == (True, False)}
        leave = sum(item.key in leaving for item in hit)
        new = sum(item.key not in old.items for item in hit)
        effect = f"{_s(leave, 'example')} {'leaves' if leave == 1 else 'leave'}."
        if new:
            effect += f" {_s(new, 'new example')} {'stays' if new == 1 else 'stay'} out."
    against = sum(e.rule == rule.id for e in diff.exceptions)
    agree = ("None of your judgements disagrees." if not against else
             f"{against} of your judgements {'disagrees and stays' if against == 1 else 'disagree and stay'} as judged.")
    return part.model_copy(update={"say": f"{part.say} {effect} {agree}"})


class Studio:
    def __init__(self, home: Path, reviewer: str, cmd: str | None, lock: BinaryIO, limit: float) -> None:
        self._home = home
        self._reviewer = reviewer
        self._cmd = cmd
        self._lock = lock
        self._limit = limit
        self._cache = Store(home / "cache")
        self._projects: dict[str, Project] = {}
        self._guard = threading.Lock()
        self.model = ModelInfo(connected=True, label=_label(cmd)) if cmd else ModelInfo(connected=False, why_not=WHY_NOT)

    def _ids(self) -> list[str]:
        folder = self._home / "projects"
        return sorted(p.name for p in folder.iterdir() if (p / "studio" / "topic.json").exists()) if folder.is_dir() else []

    def home(self) -> Home:
        cards = [(self.project(id)._topic.created, self.project(id).card()) for id in self._ids()]
        return Home(model=self.model, projects=tuple(card for _, card in sorted(cards, key=lambda c: c[0], reverse=True)))

    def create(self, new: NewProject) -> ProjectCard:
        """Make the folder. No model call."""
        sentence = new.sentence.strip()
        if len(sentence) > SENTENCE_CHARS:
            raise Problem(f"Keep the sentence under {SENTENCE_CHARS} characters. Put longer text in a material file.", 422)
        given = " ".join(new.name.split())
        name = given or " ".join(sentence.split()[:6]) or "Untitled eval set"
        with self._guard:
            id = store.slug(name, self._ids())
            topic = Topic(id=id, name=name[:120], sentence=sentence, created=datetime.now(UTC), named=bool(given))
            store.put(self._home / "projects" / id / "studio" / "topic.json", topic.model_dump_json().encode())
        return self.project(id).card()

    def project(self, id: str) -> Project:
        """Raises KeyError for an id that is not a project."""
        with self._guard:
            if id not in self._projects:
                folder = self._home / "projects" / id
                if not re.fullmatch(r"[a-z0-9-]{1,64}", id) or not (folder / "studio" / "topic.json").exists():
                    raise KeyError(id)
                self._projects[id] = Project(folder, self._reviewer, self.model, self._cmd, self._cache, self._limit)
            return self._projects[id]

    def close(self) -> None:
        with self._guard:
            for project in self._projects.values():
                project.close()
            self._projects.clear()
        self._lock.close()


def open_studio(home: Path, reviewer: str, model_cmd: str | None = None, *, limit: float = jobs.CALL_SECONDS) -> Studio:
    """Take <home>/.lock. A project finishes a revision copy that a crash cut short when it is first opened.

    Start-up calls no model. A job with no draft and no error is `interrupted`.
    """
    home = Path(home).expanduser().resolve()
    (home / "projects").mkdir(parents=True, exist_ok=True)
    lock = (home / ".lock").open("a+b")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as error:
        lock.close()
        raise RuntimeError(f"Another studio already uses the home folder {home}") from error
    return Studio(home, reviewer, model_cmd.strip() if model_cmd and model_cmd.strip() else None, lock, limit)
