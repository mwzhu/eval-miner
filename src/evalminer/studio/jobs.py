"""Model jobs. A job is one thread. It writes only under studio/jobs/<id>/ and never holds a Workbench.

`start` freezes the job's input in job.json. The job's one result is draft.json, written with one rename. The state
of a job is read from its files, so no stored flag can be wrong after a crash:

    a run that is not over      running
    the file `cancelled`        cancelled
    draft.json                  ready
    error.json                  failed
    none of these               interrupted

A job's result is draft.json or error.json. A run publishes its result and ends in one step, under its gate. A stop
the expert asks for (`cancel`) marks the job and stops the run under the same gate, so one of the two comes first: a
job that was stopped writes no result, and a result that is on disk is never taken back by a stop that came later.
`Jobs._live` is the one reading of "running". A result that cannot be stored becomes error.json with the reason.
When the app stops (`close`) it sets the stop under the same gate, so it waits for a result that is being written.

Starting the same id again runs it from the saved input. The reply cache answers every ask that finished, so only
the missing calls run. Model calls run PARALLEL at a time, each worker on its own Oracle with its own attempt folder.

An instruction (STREAM.md) is a job of the kind `instruct` in a second `Jobs` that is not exclusive, so an instruction
about one example does not wait for another one. Their calls share PARALLEL slots. The page cannot start that kind.
"""

from __future__ import annotations

import contextlib
import json
import math
import re
import threading
from collections.abc import Callable, Collection, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, TypeVar

from pydantic import BaseModel

from evalminer.llm import Ask, Oracle
from evalminer.store import Store, write_atomic
from evalminer.studio import asks, sheet
from evalminer.studio.model import (
    BATCH,
    PARALLEL,
    Check,
    FileView,
    JobKind,
    JobState,
    JobView,
    NoteRef,
    Plan,
    Pref,
    Proposed,
    Say,
    Step,
    Unread,
)
from evalminer.studio.sheet import INSTRUCT, Draft, Example
from evalminer.timeline import Frozen
from evalminer.workbench.model import Decision, Facet, RuleView, Term

T = TypeVar("T")
R = TypeVar("R")
CALL_SECONDS = 180.0
REPLY_BYTES = 1_000_000
STOP_SECONDS = 5.0
"""How long a stop waits for the thread of a job to end."""
SHOWN = 3
"""Kept and left-out examples shown to the writer, each."""
SAME_STEP = "Looking for repeated facts"
FULL = (f"The notes before this one already ask for {asks.MAX_GROWN} new examples, the most one version adds. "
        "Ask again after this version.")


class Busy(Exception):
    """Another job of this project is running."""


class Given(Frozen):
    """A job's frozen input: jobs/<id>/job.json. The thread reads nothing else."""

    id: str
    kind: JobKind | Literal["instruct"]
    started: datetime
    born: int
    """The revision the draft's rows would first be in."""
    sentence: str = ""
    plan: Plan | None = None
    rows: tuple[Example, ...] = ()
    decided: dict[str, Decision] = {}
    """Each judged example -> the expert's call."""
    said: dict[str, str] = {}
    """Each judged example -> the expert's latest words on it."""
    notes: tuple[NoteRef, ...] = ()
    """The notes the model reads."""
    replaced: tuple[NoteRef, ...] = ()
    """Notes on a judgement the expert made again since. The model does not read them, and the draft says so."""
    rules: tuple[RuleView, ...] = ()
    facets: tuple[Facet, ...] = ()
    passages: dict[str, str] = {}
    read_through: int = 0
    read_within: int | None = None
    count: int = 0
    incoming: tuple[Example, ...] = ()
    """Rows of the set files that are not in the set yet."""
    set_files: tuple[str, ...] = ()
    files: tuple[FileView, ...] = ()
    excerpts: tuple[str, ...] = ()
    prefs: tuple[Pref, ...] = ()
    """The preferences the brief tells, oldest first."""
    instruction: Say | None = None
    """For `instruct`: what the expert typed. About one example, `rows` holds that example alone."""
    states: dict[str, str] = {}
    """For `instruct`: each example of `rows` -> where it stands, as `StreamRow.state`."""
    taken: dict[str, str] = {}
    """For `instruct`: the id of every row of the set, hidden ones too -> its family. A rewrite takes none of them."""
    seen: int | None = None
    """For `instruct`: the seq of the log when this input was frozen. With `born`, it gives `Draft.saw`."""


class _Cancelled(Exception):
    pass


class _AskFailed(Exception):
    """One ask got no usable reply. The message is the reason."""


class _JobFailed(Exception):
    """The job has no result. The message is one sentence and what to do next."""


class _Run:
    """One running job: its input, its progress and its parallel model calls."""

    def __init__(self, folder: Path, given: Given, cmd: str | None, cache: Store, limit: float, reply_bytes: int,
                 slots: threading.Semaphore | None = None) -> None:
        self.given = given
        self.stop = threading.Event()
        self._folder = folder
        self._cmd, self._cache, self._limit, self._reply_bytes = cmd, cache, limit, reply_bytes
        self._slots = slots or contextlib.nullcontext()
        """Held for one model call. Runs that share it make PARALLEL calls together, however many of them work."""
        self.done = self.of = 0
        """Model calls that ended, and the calls the run knows it will make."""
        self.at_work: frozenset[str] = frozenset()
        """The examples the run still works on, for a run that goes through many."""
        self._attempt = folder / f"llm-{len(list(folder.glob('llm-*'))) + 1}"
        self._lock = threading.Lock()
        self._local = threading.local()
        self._workers = 0
        self.failures: list[str] = []
        # An instruction is not one of the page's jobs. Its run keeps a job view for the step counts alone.
        shown = "generate" if given.kind == INSTRUCT else given.kind
        self.view = JobView(id=given.id, kind=shown, state="running", say="Starting.", started=given.started)
        self.thread: threading.Thread | None = None
        self.connected = cmd is not None
        self.gate = threading.Lock()
        """Held to publish the result and to ask for a stop, so one of the two always comes first."""
        self.over = False
        """The run published its result, or ended with none. Read and written under `gate`."""

    def plan_steps(self, *steps: tuple[str, int]) -> None:
        steps = tuple(step for step in steps if step[1])
        with self._lock:
            self.view = self.view.model_copy(update={
                "steps": tuple(Step(say=say, done=0, of=of) for say, of in steps),
                "say": _progress(steps[0][0], 0, steps[0][1])})

    def advance(self, say: str, by: int = 1) -> None:
        with self._lock:
            steps = tuple(s.model_copy(update={"done": s.done + by}) if s.say == say else s for s in self.view.steps)
            line = " ".join(_progress(s.say, s.done, s.of) for s in steps if s.of)
            self.view = self.view.model_copy(update={"steps": steps, "say": line, "failed_asks": len(self.failures)})

    def _oracle(self) -> Oracle:
        if not hasattr(self._local, "oracle"):
            if self._cmd is None:
                raise _JobFailed("The app was started without a model command.")
            with self._lock:
                self._workers += 1
                home = self._attempt / f"w{self._workers}"
            self._local.oracle = Oracle(home, backend="exec", cmd=self._cmd, store=self._cache, timeout=self._limit,
                                        max_output=self._reply_bytes, stop=self.stop.is_set)
        return self._local.oracle

    def expect(self, calls: int) -> None:
        with self._lock:
            self.of += calls

    def working_on(self, examples: frozenset[str]) -> None:
        with self._lock:
            self.at_work = examples

    def finished(self, example: str) -> None:
        with self._lock:
            self.at_work = self.at_work - {example}

    def call(self, ask: Ask) -> BaseModel:
        if self.stop.is_set():
            raise _Cancelled
        try:
            with self._slots:
                outcome = self._oracle().ask([ask])[0]
        finally:
            with self._lock:
                self.done += 1
                self.of = max(self.of, self.done)
        if self.stop.is_set():
            raise _Cancelled
        if isinstance(outcome, BaseModel):
            return outcome
        reason = getattr(outcome, "reason", None) or getattr(outcome, "previous_error", None) or "no reply"
        with self._lock:
            self.failures.append(reason)
        raise _AskFailed(reason)

    def each(self, work: Callable[[T], R], items: Sequence[T]) -> list[R]:
        """`work` on every item, PARALLEL at a time, results in order."""
        if not items:
            return []
        with ThreadPoolExecutor(max_workers=PARALLEL, thread_name_prefix=f"job-{self.given.id[:8]}") as pool:
            return list(pool.map(work, items))


def _progress(say: str, done: int, of: int) -> str:
    return f"{say} {done} of {of}." if of else f"{say}."


def _s(n: int, noun: str) -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


# ---------------------------------------------------------------- what a job does


def _cause(reason: str) -> str:
    """Why a model call gave nothing, as a clause for the expert.

    `reason` is the last error of the call: what `asks` told the model about its reply, or what `llm` says of the
    command. It was not written for the expert, so only the command's own last line is passed on.
    """
    if reason.startswith("command timed out"):
        return "the model took too long to answer"
    if reason.startswith("the reply is over"):
        return "the model's answer was too long to read"
    if reason.startswith("command exited"):
        line = " ".join(reason.partition(": ")[2].strip().rsplit("\n", 1)[-1].split())
        line = line if len(line) <= 160 else line[:159].rstrip() + "…"
        return f"the model command failed with “{line}”" if line else "the model command failed"
    if reason.startswith("the command wrote over"):
        return "the model command failed"
    return "the app could not use the model's answer"


def _no_result(reason: str, one: bool) -> str:
    """Why an instruction has no result, for the expert: what happened, and what to do next.

    With `one` the instruction is about one example, and `asks.instruct_ask` names three refusals the expert can
    act on.
    """
    if one and reason == asks.NO_DROP:
        return ("The model wanted to take this example out of the set, and an instruction about one example cannot "
                "do that. To take it out, use Leave out.")
    if one and reason == asks.UNCHANGED:
        return "The model gave the example back as it is, so nothing was changed. Say what should change in other words."
    if one and reason == asks.TAKEN:
        return ("The model wrote a text that another example, or an earlier version of this one, already has, so "
                "nothing was changed. Say it again in other words, or type the text yourself.")
    cause = _cause(reason)
    return f"{cause[0].upper()}{cause[1:]}, so nothing was changed. Say it again."


def _out(row: Example, why: str, detail: str) -> Example:
    return row.model_copy(update={"status": "out", "why": why, "detail": detail})


def _verify(run: _Run, rows: Sequence[Example], plan: Plan) -> list[Example]:
    """Every new example gets a second ask. A disputed answer is left out with the reason, and a tag the text
    contradicts takes the value of the plan that fits."""
    checked: list[Example] = []
    for ask in asks.verify_asks(plan, rows, run.given.passages):
        batch = rows[len(checked):len(checked) + asks.VERIFY_BATCH]
        try:
            verdicts = {c.claim: c for c in run.call(ask).checks}
        except _AskFailed as error:
            why = f"The answer check did not run, because {_cause(str(error))}."
            checked.extend(_out(row, "not checked", why) for row in batch)
        else:
            for row in batch:
                verdict = verdicts[row.id]
                if verdict.supported:
                    misfits = [(m.tag, m.value, m.why.strip()) for m in verdict.misfits]
                    checked.append(sheet.refit(row.model_copy(update={"verified": "agreed"}), misfits))
                else:
                    disputed = row.model_copy(update={"verified": "disagreed"})
                    checked.append(_out(disputed, "answer check disagreed", verdict.reason))
        run.advance("Checking answers", len(batch))
    return checked


def _answer(run: _Run, check: Check, rows: Sequence[Example], origin: tuple[str, str] | None = None) -> dict[str, str] | str:
    """example id -> yes | no for every row, or the reason one ask failed."""
    answers: dict[str, str] = {}
    try:
        for ask in asks.tag_asks(check, rows, origin):
            answers.update({a.example: a.answer for a in run.call(ask).answers})
    except _AskFailed as error:
        return str(error)
    return answers


def _unanswered(row: Example, check: Check, why: str) -> Example:
    return row.model_copy(update={"unanswered": {**row.unanswered, check.name: why}})


def _tag_new(run: _Run, check: Check, rows: Sequence[Example]) -> list[Example]:
    """Each new example gets its answer to the check, or the reason it has none."""
    if not rows:
        return []
    answers = _answer(run, check, rows)
    if isinstance(answers, str):
        why = f"The check “{check.name}” was not answered, because {_cause(answers)}."
        return [_unanswered(row, check, why) for row in rows]
    return [row.model_copy(update={"checks": {**row.checks, check.name: answers[row.id]}}) for row in rows]


def _checked(run: _Run, rows: Sequence[Example], checks: Sequence[Check]) -> list[Example]:
    """Rows from a file get an answer to every check in use. With no model each gets the reason it has none."""
    for check in checks:
        if run.connected:
            rows = _tag_new(run, check, rows)
        else:
            why = f"The app has no model command, so the check “{check.name}” was not answered."
            rows = [_unanswered(row, check, why) for row in rows]
    return list(rows)


def _vet(run: _Run, rows: Sequence[Example], plan: Plan) -> list[Example]:
    rows = _verify(run, rows, plan)
    for check in plan.checks:
        rows = _tag_new(run, check, rows)
    return rows


def _vet_calls(rows: int, plan: Plan) -> int:
    """The model calls `_vet` makes for this many rows."""
    return math.ceil(rows / asks.VERIFY_BATCH) + len(plan.checks) * math.ceil(rows / asks.TAG_BATCH)


def _write(run: _Run, ask: Ask, slots: Sequence[sheet.Slot]) -> list[Example]:
    """The rows of one batch, as the model wrote them. A failed batch gives no rows."""
    given = run.given
    try:
        reply = run.call(ask)
    except _AskFailed:
        return []
    by_slot = {slot.n: slot for slot in slots}
    rows = []
    for one in reply.examples:
        text, answer, points = one.input.strip(), one.answer.strip(), tuple(p.strip() for p in one.points)
        name = sheet.example_id(text, answer, points)
        rows.append(Example(id=name, title=one.title.strip(), input=text, answer=answer, points=points,
                            tags=by_slot[one.slot].tags, origin="generated", born=given.born, family=name,
                            at=given.started, ask=ask.key, sources=tuple(one.passages)))
    run.advance("Writing examples", len(rows))
    return rows


def _in_set(given: Given) -> list[Example]:
    """The examples the set holds: not left out by a check, unless the expert kept it, and not left out by the expert."""
    return [row for row in given.rows if given.decided.get(row.id, row.status) == "in"]


def _grow(
    run: _Run, batches: Sequence[tuple[Ask, Sequence[sheet.Slot], Plan]], held: Sequence[Example],
    known: Collection[str] = (),
) -> tuple[list[list[Example]], bool]:
    """The new rows of each batch, and whether the search for repeated facts ran in full.

    Every batch is written first, because the writers run side by side and cannot see each other's examples. Then
    the answer checks and the search for repeated facts run side by side. `held` is what the set holds. A written
    row whose id is in `known` is dropped before any check, so no other new row is left out as its repeat.
    """
    wrote = [[row for row in rows if row.id not in known]
             for rows in run.each(lambda batch: _write(run, batch[0], batch[1]), batches)]

    def look(ask: Ask, compared: int) -> Sequence[asks.SameGroup] | None:
        try:
            return run.call(ask).groups
        except _AskFailed:
            return None
        finally:
            run.advance(SAME_STEP, compared)

    new = _unique([row for rows in wrote for row in rows])
    looking = [(ask, len(new[n * asks.SAME_BATCH:(n + 1) * asks.SAME_BATCH]))
               for n, ask in enumerate(asks.same_asks(new, held))]
    run.expect(len(looking) + sum(_vet_calls(len(rows), batch[2]) for rows, batch in zip(wrote, batches)))
    work = [*(lambda one=one: look(*one) for one in looking),
            *(lambda rows=rows, plan=batch[2]: _vet(run, rows, plan) for rows, batch in zip(wrote, batches))]
    done = run.each(lambda one: one(), work)
    found, vetted = done[:len(looking)], done[len(looking):]
    groups = [(group.fact.strip(), group.examples) for reply in found if reply is not None for group in reply]
    kept = {row.id: row for row in sheet.repeats(_unique([row for rows in vetted for row in rows]), groups,
                                                 {row.id: row.title for row in held})}
    return [[kept[row.id] for row in rows] for rows in vetted], all(reply is not None for reply in found)


def _shown(given: Given) -> list[tuple[Example, Decision, str]]:
    rows = {row.id: row for row in given.rows}
    shown: list[tuple[Example, Decision, str]] = []
    for decision in ("in", "out"):
        picked = [name for name, call in given.decided.items() if call == decision and name in rows][-SHOWN:]
        shown.extend((rows[name], decision, given.said.get(name, "")) for name in picked)
    return shown


def _batches(
    run: _Run, plan: Plan, slots: Sequence[sheet.Slot], avoid: Sequence[Example], wanted: tuple[str, str] | None = None,
) -> list[tuple[Ask, Sequence[sheet.Slot]]]:
    given = run.given
    brief = sheet.brief(plan, given.rules, given.prefs)
    made = asks.write_asks(plan, brief, slots, _shown(given), given.passages, avoid, wanted)
    return [(ask, slots[n * BATCH:(n + 1) * BATCH]) for n, ask in enumerate(made)]


def _landing(rows: Sequence[Example], plan: Plan) -> list[Example]:
    """The rows as they land in the set while every check of the plan stays in use. The draft keeps them unsettled."""
    names = {check.name for check in plan.checks}
    return [sheet.settle(row, names) for row in rows]


def _new_part(id: str, say: str, rows: Sequence[Example], notes: Sequence[NoteRef] = ()) -> Proposed:
    left = sum(row.status == "out" for row in rows)
    tail = f" {_s(left, 'more candidate')} left out by a check." if left else ""
    return Proposed(id=id, kind="new", say=f"{say}.{tail}", notes=tuple(notes), after=tuple(sheet.view(r) for r in rows))


def _unique(rows: Sequence[Example]) -> list[Example]:
    return list({row.id: row for row in rows}.values())


def _plan(run: _Run) -> Draft:
    given = run.given
    run.plan_steps(("Drafting a plan", 1))
    try:
        reply = run.call(asks.plan_ask(given.sentence, given.files, given.excerpts))
    except _AskFailed as error:
        raise _JobFailed(f"The model gave no usable plan: {error}. Run it again, or write the plan yourself.") from None
    return Draft(job=given.id, kind="plan", read_through=given.read_through, plan=asks.plan_of(reply, given.count or 40),
                 name=asks.set_name(reply), summary="The plan is ready. Change what you like, then write the examples.")


def _import(run: _Run) -> Draft:
    given = run.given
    plan, incoming = sheet.adopt(given.plan, given.incoming, {row.id for row in given.rows})
    if not incoming:
        raise _JobFailed("The file holds no example that the set does not have yet. Add another file.")
    incoming = _checked(run, incoming, plan.checks)
    part = _new_part(sheet.IMPORT, f"{_s(len(incoming), 'example')} from your file", _landing(incoming, plan))
    return Draft(job=given.id, kind="import", read_through=given.read_through, read_within=given.read_within, plan=plan,
                 rows=tuple(incoming),
                 parts=(part,), files=given.set_files, summary=f"{_s(len(incoming), 'example')} read from your file.")


def _generate(run: _Run) -> Draft:
    given = run.given
    plan, incoming = sheet.adopt(given.plan, given.incoming, {row.id for row in given.rows})
    incoming = _checked(run, incoming, plan.checks)
    have = [*given.rows, *incoming]
    slots = sheet.allocate(plan, sheet.tally(have), given.count)
    run.plan_steps(("Writing examples", len(slots)), ("Checking answers", len(slots)), (SAME_STEP, len(slots)))
    wrote, looked = _grow(run, [(*batch, plan) for batch in _batches(run, plan, slots, have)],
                          [*_in_set(given), *(row for row in incoming if row.status == "in")])
    rows = _unique([row for batch in wrote for row in batch])
    if not rows and not incoming:
        raise _JobFailed(f"No example was written. {_failure(run)} Run it again.")
    parts = []
    if incoming:
        parts.append(_new_part(sheet.IMPORT, f"{_s(len(incoming), 'example')} from your file", _landing(incoming, plan)))
    if rows:
        landing = _landing(rows, plan)
        parts.append(_new_part("write", f"{_s(sum(r.status == 'in' for r in landing), 'new example')}", landing))
    summary = f"{len(rows)} of {len(slots)} written.{_checks_said(rows, looked)}"
    if run.failures:
        summary += " " + _failure(run)
    return Draft(job=given.id, kind="generate", read_through=given.read_through, read_within=given.read_within, plan=plan,
                 rows=(*incoming, *rows),
                 parts=tuple(parts), files=given.set_files, summary=summary, failed_asks=len(run.failures))


def _checks_said(rows: Sequence[Example], looked: bool) -> str:
    """What the checks changed on the new rows, for the job's sentence. Empty when they changed nothing.

    `looked` is False when a call that looks for repeated facts failed.
    """
    said = []
    moved = sum(bool(row.retagged) for row in rows)
    if moved:
        said.append(f"The answer check changed a tag on {_s(moved, 'example')}.")
    repeated = sum(row.same is not None for row in rows)
    if repeated:
        said.append(f"{_s(repeated, 'example')} {'is' if repeated == 1 else 'are'} left out because another example "
                    "tests the same fact.")
    if not looked:
        said.append("The check for repeated facts failed, so the set may test one fact twice.")
    return "".join(f" {one}" for one in said)


def _failure(run: _Run) -> str:
    if not run.failures:
        return ""
    count = "One call" if len(run.failures) == 1 else f"{len(run.failures)} calls"
    return f"{count} to the model failed: {run.failures[0]}."


def _terms(when: Sequence[asks.TermReply]) -> list[Term]:
    return [Term(facet=t.facet, values=tuple(t.values)) for t in when]


def _revise(run: _Run) -> Draft:
    given = run.given
    plan, notes = given.plan, given.notes
    rows = {row.id: row for row in given.rows}
    brief = sheet.brief(plan, given.rules, given.prefs)
    run.plan_steps(("Reading your notes", 1))
    reply = asks.ReadReply(fixes=[], lessons=[], checks=[], more=[], skipped=[])
    if notes:
        try:
            reply = run.call(asks.read_ask(notes, rows, given.decided, plan, brief, given.facets))
        except _AskFailed as error:
            raise _JobFailed(f"The model could not read the notes: {error}. Run it again.") from None
    left = [(notes[skip.note - 1], skip.why.strip()) for skip in reply.skipped]
    left += [(note, sheet.REPLACED) for note in given.replaced]
    parts: dict[str, Proposed] = {}

    fixes: dict[str, list[NoteRef]] = {}
    for fix in reply.fixes:
        said = fixes.setdefault(fix.example, [])
        if notes[fix.note - 1] not in said:
            said.append(notes[fix.note - 1])
    tally, slot_n, budget, more = sheet.tally(given.rows), 1, asks.MAX_GROWN, []
    for one in reply.more:
        count = min(one.count, budget)
        if not count:
            left.append((notes[one.note - 1], FULL))
            continue
        budget -= count
        picks = {pick.tag: pick.value.strip() for pick in one.where}
        fixed = {axis.name: picks[axis.name] for axis in plan.axes if axis.name in picks}
        grown = plan.model_copy(update={"axes": tuple(
            axis if fixed.get(axis.name, axis.values[0]) in axis.values
            else axis.model_copy(update={"values": (*axis.values, fixed[axis.name])}) for axis in plan.axes)})
        slots = sheet.allocate(grown, tally, count, start=slot_n, fixed=fixed)
        slot_n += count
        what = (" where " + " and ".join(f"{tag} is {value}" for tag, value in fixed.items()) if fixed
                else ", spread over every tag" if plan.axes else "")
        if count < one.count:
            what += f". Your note asked for {one.count}, and one version adds at most {asks.MAX_GROWN} new examples"
        more.append((notes[one.note - 1], what, [(*batch, grown) for batch in _batches(run, grown, slots, given.rows)],
                     count))
    writing = sum(count for *_, count in more) + len(fixes)
    run.plan_steps(("Reading your notes", 1), ("Writing examples", writing), ("Checking answers", writing),
                   (SAME_STEP, writing - len(fixes)), ("Answering checks", len(reply.checks)))
    run.advance("Reading your notes")

    def rewrite(job: tuple[str, list[NoteRef]]) -> tuple[Example | None, str]:
        row, said = rows[job[0]], job[1]
        note = said[0].model_copy(update={"text": "\n".join(n.text for n in said)})
        ask = asks.rewrite_ask(plan, brief, row, note, given.passages, given.rows)
        try:
            one = run.call(ask)
        except _AskFailed as error:
            return None, str(error)
        text, answer, points = one.input.strip(), one.answer.strip(), tuple(p.strip() for p in one.points)
        new = Example(id=sheet.example_id(text, answer, points), title=one.title.strip(), input=text, answer=answer,
                      points=points, tags=asks.tags_of(one.tags, plan, "the rewrite"), origin="rewritten",
                      born=given.born, family=row.family,
                      at=given.started, replaces=row.id, note=note.seq, ask=ask.key, sources=tuple(one.passages))
        run.advance("Writing examples")
        return _vet(run, [new], plan)[0], ""

    rewritten = run.each(rewrite, list(fixes.items()))
    flat = [(index, batch) for index, (_, _, batches, _) in enumerate(more) for batch in batches]
    wrote, looked = _grow(run, [batch for _, batch in flat], _in_set(given))
    grown_rows: dict[int, list[Example]] = {}
    for (index, _), batch in zip(flat, wrote):
        grown_rows.setdefault(index, []).extend(batch)

    new_rows: list[Example] = []
    for (name, said), (new, reason) in zip(fixes.items(), rewritten):
        if new is None:
            left.extend((n, f"The model could not rewrite this example: {reason}.") for n in said)
            continue
        new_rows.append(new)
        parts[f"fix-{name}"] = Proposed(id=f"fix-{name}", kind="fix", say="Rewrote 1 example.", notes=tuple(said),
                                        before=sheet.view(rows[name]), after=(sheet.view(new),))
    for index, (note, what, _, count) in enumerate(more):
        made = _unique(grown_rows.get(index, []))
        if not made:
            left.append((note, f"The model did not write the examples. {_failure(run)}".strip()))
            continue
        new_rows.extend(made)
        landing = _landing(made, plan)
        kept = sum(row.status == "in" for row in landing)
        parts[f"more-{index + 1}"] = _new_part(f"more-{index + 1}", f"{_s(kept, 'new example')}{what}", landing, [note])
    new_rows = _unique(new_rows)

    def question(one: asks.CheckReply) -> tuple[Check, dict[str, str] | str, list[Example]]:
        note = notes[one.note - 1]
        check = Check(name=one.name.strip(), question=one.question.strip(), bad=one.bad, born=given.born, note=note)
        origin = None
        about = sheet.example_of(note.item) if note.item else None
        if about in rows and about in given.decided:
            good = "no" if check.bad == "yes" else "yes"
            origin = (about, check.bad if given.decided[about] == "out" else good)
        answers = _answer(run, check, list(given.rows), origin)
        tagged = _tag_new(run, check, new_rows) if not isinstance(answers, str) else list(new_rows)
        run.advance("Answering checks")
        return check, answers, tagged

    answered: dict[str, dict[str, str]] = {}
    for one, (check, answers, tagged) in zip(reply.checks, run.each(question, list(reply.checks))):
        note = notes[one.note - 1]
        if isinstance(answers, str):
            left.append((note, "The model could not answer the check question for every example, so the lesson is "
                               f"not proposed: {answers}."))
            continue
        answered[check.name] = answers
        by_id = {row.id: row for row in tagged}
        merged = []
        for row in new_rows:
            got = by_id[row.id]
            merged.append(row.model_copy(update={"checks": {**row.checks, **got.checks},
                                                 "unanswered": {**row.unanswered, **got.unanswered}}))
        new_rows = merged
        made = sheet.rule([Term(facet=check.name, values=(check.bad,)), *_terms(one.when)], {}, note.text)
        _lesson(parts, made, note, check)
    for one in reply.lessons:
        edits = {one.set_tag: one.set_value} if one.set_tag else {}
        _lesson(parts, sheet.rule(_terms(one.when), edits, notes[one.note - 1].text), notes[one.note - 1], None)

    unread = _not_acted_on([*notes, *given.replaced], list(parts.values()), left)
    fresh = {row.id: row for row in new_rows}
    listed = tuple(part.model_copy(update={"after": tuple(sheet.view(fresh[sheet.example_of(v.key)]) for v in part.after)})
                   for part in parts.values())
    kinds = [_s(sum(p.kind == "fix" for p in listed), "rewrite"), _s(sum(p.kind == "lesson" for p in listed), "lesson"),
             _s(sum(len(p.after) for p in listed if p.kind == "new"), "new example"), f"{len(unread)} not acted on"]
    summary = f"{_s(len(notes) + len(given.replaced), 'note')} read: {', '.join(kinds)}.{_checks_said(new_rows, looked)}"
    if run.failures:
        # A note that got a part is not under "Not acted on", so this is where a failed call for it shows.
        summary += " " + _failure(run)
    return Draft(job=given.id, kind="revise", read_through=given.read_through, read_within=given.read_within, plan=plan,
                 rows=tuple(new_rows), parts=listed, unread=unread, checks=answered, failed_asks=len(run.failures),
                 summary=summary)


def _not_acted_on(notes: Sequence[NoteRef], parts: Sequence[Proposed], left: Sequence[tuple[NoteRef, str]]) -> tuple[Unread, ...]:
    """Invariant N by note identity: each note is in one part or more, or once here with every reason, never both.

    `left` holds each reason a note was not acted on. A note that still got a part is not listed.
    """
    acted = [[sheet.note_id(n) for n in part.notes] for part in parts]
    in_parts = {name for names in acted for name in names}
    reasons: dict[tuple[int, int], tuple[NoteRef, list[str]]] = {}
    for note, why in left:
        reasons.setdefault(sheet.note_id(note), (note, []))[1].append(why)
    unread = tuple(Unread(note=note, why=" ".join(whys)) for name, (note, whys) in sorted(reasons.items())
                   if name not in in_parts)
    names = [sheet.note_id(n) for n in notes]
    whole = len(set(names)) == len(names) and in_parts | {sheet.note_id(u.note) for u in unread} == set(names)
    if not whole or any(len(set(names)) != len(names) for names in acted):
        raise _JobFailed("The proposal lost track of a note. Run it again.")
    return unread


def _lesson(parts: dict[str, Proposed], made, note: NoteRef, check: Check | None) -> None:
    """One part per rule. Two notes that give the same rule share it."""
    key = f"lesson-{made.id}"
    if key in parts:
        if note not in parts[key].notes:
            parts[key] = parts[key].model_copy(update={"notes": (*parts[key].notes, note)})
    else:
        say = sheet.sentence(made)
        parts[key] = Proposed(id=key, kind="lesson", say=f"New lesson: {say[:1].lower()}{say[1:]}.", notes=(note,),
                              rule=made, check=check)


def _made(given: Given, row: Example, reply: asks.InstructReply, ask: Ask) -> Example:
    """The row a rewrite gives: the next text of the family of `row`. Nothing checks it again, and nothing judges it."""
    text, answer, points = reply.input.strip(), reply.answer.strip(), tuple(p.strip() for p in reply.points)
    return Example(id=asks.rewrite_id(reply, row, given.taken), title=reply.title.strip(), input=text, answer=answer,
                   points=points, tags=asks.tags_of(reply.tags, given.plan, "the rewrite"),
                   checks={pick.check: pick.answer for pick in reply.checks}, origin="rewritten", born=given.born,
                   family=row.family, at=given.started, replaces=row.id, ask=ask.key)


def _grown(asked: int, wrote: int) -> str:
    """The line of an instruction for new examples: empty when every one was written, and the shortfall when not."""
    if wrote >= asked:
        return ""
    if asked == 1:
        return "The model did not write the example you asked for."
    return f"The model wrote {wrote} of the {asked} examples you asked for."


def _instruct(run: _Run) -> Draft:
    """Carry out what the expert typed. The draft holds what would change. A landing decides what of it the set takes."""
    given = run.given
    said, plan = given.instruction, given.plan
    brief = sheet.brief(plan, given.rules, given.prefs)
    def ask_for(row: Example, whole: bool) -> Ask:
        return asks.instruct_ask(said.text, row, given.states.get(row.id, "check"), plan, brief, given.taken, whole=whole)

    def draft(say: str, remember: str = "", **made: object) -> Draft:
        return Draft(job=given.id, kind=INSTRUCT, read_through=given.read_through, plan=plan, summary=say.strip(),
                     remember=remember.strip(), failed_asks=len(run.failures),
                     saw=None if given.seen is None else (given.seen, given.born - 1), **made)

    def grow(count: int, wanted: tuple[str, str] | None) -> list[Example]:
        slots = sheet.allocate(plan, sheet.tally(given.rows), count)
        batches = _batches(run, plan, slots, given.rows, wanted)
        run.expect(len(batches))
        # An example is named by its text, and its family by the text it first had. A written example that bears
        # the name of a row of the set, or of a family that is live in it, is no new example: the landing takes
        # none, by this same rule. So it is not counted, and it is gone before the checks. The set also holds rows
        # that are not live: the undo of an edit keeps the typed text, hidden. Such a row has a name that is taken,
        # and its family is live only while an example of that family is.
        known = {*given.taken, *(row.family for row in given.rows)}
        wrote, _ = _grow(run, [(*batch, plan) for batch in batches], _in_set(given), known)
        return _unique([row for batch in wrote for row in batch])

    if said.scope == "new":
        # The expert asked for new examples and for nothing else. No example of the set is put to the model for a
        # change, and `every` stays off, so the landing takes no row that replaces one.
        words = said.text.strip()
        added = grow(said.count, (words, "") if words else None)
        if run.failures and not added:
            raise _JobFailed(_no_result(run.failures[0], one=False))
        return draft(_grown(said.count, len(added)), rows=tuple(added))

    if said.scope == "one":
        row = given.rows[0]
        run.expect(1)
        ask = ask_for(row, False)
        try:
            reply = run.call(ask)
        except _AskFailed as error:
            raise _JobFailed(_no_result(str(error), one=True)) from None
        return draft(reply.say, reply.remember, rows=(_made(given, row, reply, ask),) if reply.action == "rewrite" else ())

    run.expect(1)
    states = [(row, given.states.get(row.id, "check")) for row in given.rows]
    try:
        route = run.call(asks.route_ask(said.text, states, brief))
    except _AskFailed as error:
        raise _JobFailed(_no_result(str(error), one=False)) from None
    rewritten: list[Example] = []
    dropped: list[str] = []
    if route.each:
        todo = [row for row, state in states if state != "out"]
        # The marks first, so a read that sees the count sees the examples it counts.
        run.working_on(frozenset(row.id for row in todo))
        run.expect(len(todo))

        def work(row: Example) -> tuple[Ask, asks.InstructReply] | None:
            ask = ask_for(row, True)
            try:
                return ask, run.call(ask)
            except _AskFailed:
                return None
            finally:
                run.finished(row.id)

        for row, got in zip(todo, run.each(work, todo)):
            if got is None:
                continue
            ask, reply = got
            if reply.action == "rewrite":
                rewritten.append(_made(given, row, reply, ask))
            elif reply.action == "drop" and given.states.get(row.id) == "check":
                # The model may ask for any example to go. Only one the expert has not judged does.
                dropped.append(row.id)
    added = grow(route.add, (said.text, route.about.strip())) if route.add else []
    if run.failures and not (rewritten or dropped or added):
        raise _JobFailed(_no_result(run.failures[0], one=False))
    return draft(route.say, route.remember, rows=(*rewritten, *added), dropped=tuple(dropped), every=route.each)


RUNNERS: dict[str, Callable[[_Run], Draft]] = {"plan": _plan, "generate": _generate, "revise": _revise, "import": _import,
                                               INSTRUCT: _instruct}
RESULTS: tuple[tuple[str, JobState], ...] = (("cancelled", "cancelled"), ("draft.json", "ready"), ("error.json", "failed"))
"""The file that says how a job ended, and the state it gives. The first one that exists wins."""


# ---------------------------------------------------------------- the jobs of one project


def _stopped_on(error: Exception, kind: str) -> str:
    """The content of error.json for an error no job step expected.

    The expert reads the sentence of an instruction beside their own words, so it names no error. The error
    itself is kept in the file.
    """
    if kind == INSTRUCT:
        return json.dumps({"error": "The app hit an error while it worked on this, so nothing was changed. Say it again.",
                           "detail": f"{type(error).__name__}: {error}"})
    return json.dumps({"error": f"The job stopped on an error ({type(error).__name__}: {error}). Run it again."})


class Jobs:
    """Runs asks on threads. Writes only under `root`. Never holds a Workbench."""

    def __init__(self, root: Path, cmd: str | None, cache: Store, limit: float = CALL_SECONDS,
                 reply_bytes: int = REPLY_BYTES, *, exclusive: bool = True) -> None:
        self._root = root
        self._cmd, self._cache, self._limit, self._reply_bytes = cmd, cache, limit, reply_bytes
        self._exclusive = exclusive
        """One job at a time. Without it jobs run side by side, and those about one example share `_slots`."""
        self._slots = None if exclusive else threading.BoundedSemaphore(PARALLEL)
        self._runs: dict[str, _Run] = {}
        self._lock = threading.Lock()
        self._admit = threading.Lock()
        """Held while a job is admitted and started, so two calls never both find no job running."""
        self._heads: dict[str, tuple[datetime, JobKind]] = {}
        self._ready: dict[str, tuple[int, JobView]] = {}

    def _head(self, id: str) -> tuple[datetime, JobKind] | None:
        """When the job started and its kind. job.json never changes, so it is read once."""
        if id not in self._heads:
            try:
                given = Given.model_validate_json((self._root / id / "job.json").read_bytes())
            except (OSError, ValueError):
                return None
            self._heads[id] = (given.started, given.kind)
        return self._heads[id]

    def _folder(self, id: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", id):
            raise ValueError("Choose a job id of letters, digits, - and _.")
        return self._root / id

    def _started(self, id: str) -> _Run | None:
        """The job's run while its thread is alive. It may be over: read `over` under the run's gate."""
        with self._lock:
            run = self._runs.get(id)
        return run if run is not None and run.thread is not None and run.thread.is_alive() else None

    def _live(self, id: str) -> _Run | None:
        """The job's run while it still works. A run that published its result is over, even with its thread alive."""
        run = self._started(id)
        if run is None:
            return None
        with run.gate:
            return None if run.over else run

    def running(self) -> str | None:
        with self._lock:
            ids = list(self._runs)
        return next((id for id in ids if self._live(id)), None)

    def start(self, given: Given) -> None:
        """Freeze the input and return at once. The same id again runs from the saved input. Raises Busy."""
        folder = self._folder(given.id)
        with self._admit:
            live = self.running()
            if self._live(given.id) or ((folder / "draft.json").exists() and not (folder / "cancelled").exists()):
                return
            if live and self._exclusive:
                raise Busy(live)
            saved = folder / "job.json"
            if saved.exists():
                given = Given.model_validate_json(saved.read_bytes())
            else:
                write_atomic(saved, given.model_dump_json())
            # A discarded draft goes before the mark that hides it. Else this run would show it as its own result.
            for stale in ("draft.json", "error.json", "cancelled"):
                (folder / stale).unlink(missing_ok=True)
            # A run that goes through the whole set bounds its own calls (`_Run.each`), so it takes no shared slot.
            shared = self._slots if given.instruction is not None and given.instruction.scope == "one" else None
            run = _Run(folder, given, self._cmd, self._cache, self._limit, self._reply_bytes, shared)
            run.thread = threading.Thread(target=self._work, args=(run, folder), name=f"job-{given.id[:8]}", daemon=True)
            with self._lock:
                # Registered and started in one step, so `close` never meets a thread that has not started.
                self._runs[given.id] = run
                run.thread.start()

    def _work(self, run: _Run, folder: Path) -> None:
        name, text = "", ""
        try:
            name, text = "draft.json", RUNNERS[run.given.kind](run).model_dump_json()
        except _Cancelled:
            pass
        except _JobFailed as error:
            name, text = "error.json", json.dumps({"error": str(error)})
        except Exception as error:  # noqa: BLE001 - a job never takes the server down, it reports
            name, text = "error.json", _stopped_on(error, run.given.kind)
        with run.gate:
            try:
                if name and not run.stop.is_set():
                    try:
                        write_atomic(folder / name, text)
                    except Exception as error:  # noqa: BLE001 - a result that cannot be stored is a failed job, and says why
                        write_atomic(folder / "error.json", _stopped_on(error, run.given.kind))
            finally:
                run.over = True

    def ids(self, kind: JobKind | None = None) -> list[str]:
        """Every job, oldest first."""
        if not self._root.is_dir():
            return []
        heads = [(self._head(folder.name), folder.name) for folder in self._root.iterdir()]
        return [name for head, name in sorted((h, n) for h, n in heads if h) if kind in (None, head[1])]

    def live(self, id: str) -> _Run | None:
        """The job's run while it still works, for its progress."""
        return self._live(id)

    def phase(self, id: str) -> JobState | None:
        """The job's state, read from its thread and its files, for a job that has no `JobView`. None: no such job."""
        folder = self._folder(id)
        if self._live(id):
            return "running"
        if not (folder / "job.json").exists():
            return None
        return _ended(folder)

    def view(self, id: str | None = None) -> JobView | None:
        """The job's state, read from its thread and its files. None: the newest job."""
        if id is None:
            ids = self.ids()
            return self.view(ids[-1]) if ids else None
        folder = self._folder(id)
        run = self._live(id)
        if run:
            return run.view
        head = self._head(id)
        if head is None:
            return None
        base = JobView(id=id, kind=head[1], state="interrupted", started=head[0],
                       say="The app stopped while this was running. Run it again: finished model calls are kept.")
        state = _ended(folder)
        if state == "cancelled":
            say = "Discarded. Nothing was changed." if (folder / "draft.json").exists() else "Stopped. Nothing was changed."
            return base.model_copy(update={"state": "cancelled", "say": say, "finished": _when(folder / "cancelled")})
        if state == "ready":
            stamp = (folder / "draft.json").stat().st_mtime_ns
            if self._ready.get(id, (0, None))[0] != stamp:
                draft = self.draft(id)
                rows = sheet.expected(draft)
                self._ready[id] = (stamp, base.model_copy(update={
                    "state": "ready", "say": draft.summary or "Ready.", "finished": _when(folder / "draft.json"),
                    "written": sum(row.status == "in" for row in rows),
                    "left_out": sum(row.status == "out" for row in rows), "failed_asks": draft.failed_asks}))
            return self._ready[id][1]
        if state == "failed":
            error = json.loads((folder / "error.json").read_text())["error"]
            return base.model_copy(update={"state": "failed", "say": error, "error": error,
                                           "finished": _when(folder / "error.json")})
        return base

    def cancel(self, id: str) -> JobView | None:
        self.stop(id)
        return self.view(id)

    def stop(self, id: str) -> None:
        """Stop the job when it still works, and mark it stopped when it has no result. A result on disk stays."""
        folder = self._folder(id)
        run, stopped = self._started(id), False
        if run:
            with run.gate:
                # Read and acted on under one hold of the gate. A run that is over keeps its result: the stop came second.
                stopped = not run.over
                if stopped:
                    write_atomic(folder / "cancelled", "")
                    run.stop.set()
        if stopped:
            run.thread.join(timeout=STOP_SECONDS)
        elif (folder / "job.json").exists() and not (folder / "draft.json").exists() and not (folder / "error.json").exists():
            write_atomic(folder / "cancelled", "")

    def discard(self, id: str) -> None:
        """The expert turned the draft down. Starting the id again removes it and makes it anew from the cached replies."""
        write_atomic(self._folder(id) / "cancelled", "")

    def draft(self, id: str) -> Draft:
        """Raises KeyError when the job has no draft, or the expert discarded it."""
        folder = self._folder(id)
        try:
            if (folder / "cancelled").exists():
                raise KeyError(id)
            return Draft.model_validate_json((folder / "draft.json").read_bytes())
        except OSError:
            raise KeyError(id) from None

    def given(self, id: str) -> Given:
        try:
            return Given.model_validate_json((self._folder(id) / "job.json").read_bytes())
        except OSError:
            raise KeyError(id) from None

    def close(self) -> None:
        """Stop every thread and the model calls it started. A stopped job is `interrupted` on the next start."""
        with self._lock:
            runs = list(self._runs.values())
        for run in runs:
            # Under the gate, so a result that is being written is on disk before the app lets go of the home. A run
            # that reads the stop after this writes no result, however long its thread lives.
            with run.gate:
                run.stop.set()
        for run in runs:
            if run.thread:
                run.thread.join(timeout=STOP_SECONDS)


def _ended(folder: Path) -> JobState:
    """How a job that does not run ended, from its files."""
    return next((state for name, state in RESULTS if (folder / name).exists()), "interrupted")


def _when(path: Path) -> datetime:
    return datetime.fromtimestamp(path.stat().st_mtime, UTC)
