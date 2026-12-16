"""A stand-in studio server for building and checking the page. Every word it serves is invented.

    python tests/studio/mock_studio.py [--port 8791] [--no-model] [--fail-once KIND] [--seed] [--speed 1.0]
                                       [--lag "POST /api/studio/plan=2"] [--static DIR]
    python tests/studio/mock_studio.py --check

It serves the static pages and answers every studio route and, under /p/<id>, every workbench route.
Each response is built from the types in `evalminer.studio.model` and `evalminer.workbench.model` and
dumped with `model_dump(mode="json")`, so a shape cannot drift from the contract. It keeps everything
in memory. It is not the studio and not the core: both are imitated only far enough to show every
state of the page. No model is called and the trust number is made up.

What is scripted:
- a job has no thread. Its progress is worked out from the clock on every read, so it moves through
  its steps over a few seconds (`--speed 3` makes it three times faster) and then turns `ready`.
- `plan` fills in the canned plan (NBA rules and the salary cap). `generate` writes the plan's count
  of examples from a bank of 17 questions, and leaves two out as a code check would. `import` reads
  the uploaded set. On a project with no set yet, `generate` also keeps the rows of an uploaded set.
- `revise` reads the notes written since the last version, by these fixed tests:
    a note on an answer you left out               -> a fix: that example rewritten. "easy" in the note
                                                      also moves its first tag to the last value
    a note for the whole set that says "season"    -> a lesson that the model reads, with its question
    a note for the whole set that says "history"   -> a lesson the engine refuses for now. It waits
    a note for the whole set that says "more"      -> named as the reason for the new examples
    a note on a judgement that was made again      -> "Not acted on": the note was set aside
    any other note                                 -> "Not acted on", with a reason
  Six new examples are always proposed. A later `generate` proposes its rows as the part `write`, and
  the rows of a file that is not in the set yet as the part `import`. A waiting lesson that one of
  them matches comes back as a locked part.
- `--no-model`: the model is not connected. `plan`, `generate` and `revise` answer 409.
- `--fail-once KIND`: the first job of that kind fails half way. Running the same id again works.
- `--seed`: the home starts with two projects, one open and one whose job was interrupted.
- `--lag "METHOD /end/of/path=SECONDS"` (repeatable): an answer to that method whose path ends that way
  is worked out at once and sent that much later, so a slow answer can arrive after a newer one.
- `--static DIR`: serve the page files from another folder.

The stream (docs/workbench/studio/STREAM.md) is scripted by reads and not by the clock. An instruction moves
one step each time GET /api/studio is read, so the same requests always give the same answers:
- an instruction is `queued` until the first read after it was sent. Then it runs: for 2 more reads when it is
  about one example, for 3 when it is about the whole set. Then it is `ready`, and POST /api/studio/land puts
  it into the set. A second instruction on the same example waits for the first. "slow" in the instruction
  makes it run six times as many reads, so there is time to open an editor on its example before it lands.
- the words of the instruction pick what the scripted model does:
    "remember", "always", "never", "from now on"  -> answered. The instruction becomes a preference
    ends with "?"                                  -> answered. Nothing changes
    "fail"                                         -> failed, with a sentence
    "short"                                        -> the answer is cut to its first sentence
    "hard"                                         -> the question asks for more, and the first tag moves up
    "date", "wrong", "fix" on a canned wrong answer -> the corrected answer
    anything else                                  -> one sentence is added to the answer
  About the whole set, "add N" at the start only adds N examples, five at most. Any other text rewrites every
  second example in the set and adds one. "drop", "remove" or "leave out" also leaves one unjudged example out.
- an edit lands inside its request. Undo, stop, dismiss and forget answer at once.
- `--seed` also makes "NBA small set": nine examples, two of them kept (one through an edit), two left out,
  and two notes from before the stream that wait as offers. With a model connected, one instruction has landed
  on an example the expert had kept: its row is back in "to check" with `changed.was_kept`, and the instruction
  counts it in `unkept`.
- `--check`: drive every stream route in this process, read each answer back through its contract type, and
  exit. It is the mock's contract test.

Where the studio decides something, the mock decides the same way, so the page cannot lean on a
behaviour only the mock has:
- one proposal at a time: while one waits, a new job and the plan route answer 409.
- a proposal's preview is made again on every read, so a judgement saved after it shows as `stale`.
- a commit that carries a `rebase` must be the waiting proposal's change, else 409 `{say}`.
- a discarded proposal is gone, and its job reads `cancelled`. A `plan` job stays `ready`.
- a lesson that would change nothing is never in `accepted`. It goes to `plan.waiting` on apply.
- a note is named by `(seq, nth)`, and a version reads only the notes its job was started with.
- in a set file the last column with a use wins, and each column is sampled on its own.
- a landing commits its own change. A change with a `rebase` that the page sends is refused.
- an example that a landing replaced is left out by default, so the landing's own "out" on a kept example is
  not listed among the expert's one-offs, and an undo does not add one either.
- text typed on an example counts as kept: "in" on the example and on its answer. Text a model wrote is never
  judged by a landing, and a kept example that a model rewrote goes back to "to check". Its row says so with
  `changed.was_kept`, and the instruction counts it in `unkept`. A typed edit sets neither.
- an instruction about the whole set skips an example that changed, or that the expert judged, after the
  instruction started, and counts it in `skipped`. One about one example fails with a sentence instead, and
  so does one about the whole set when every example it would change was skipped. Nothing is changed then.
- an edit names the row it was typed on and, when the page sends it, the family of that row. A row that is
  no longer the live row of that family is refused with 409: the example changed while the expert typed.
- `SaidView.ended` is when an instruction stopped waiting and working, and it stays. An instruction that still
  waits or works is always listed, and the limit of 30 cuts only the others.
- `SaidView.unkept` and `Changed.was_kept` are true now, not when the landing happened: they count a kept
  example whose text is new only while that text is the live one and the expert has not judged it.

The engine half is a small imitation of `core.step` for sets where every example has one answer: a
judgement beats a rule, a rule beats what was written, and an example whose answer is out is out.
A commit on an old base gets 409 `stale`, and so does a second judgement with no `revises`. There are
no contests and no waiting items. A change whose `rebase` names the proposed version installs it.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sys
import threading
import time
from collections.abc import Collection
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src")]

from pydantic import BaseModel, ValidationError  # noqa: E402

from evalminer.studio import model as s  # noqa: E402
from evalminer.workbench import model as m  # noqa: E402

STATIC = ROOT / "src" / "evalminer" / "workbench" / "static"
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}
JSON = "application/json"
REVIEWER = "dana"
SET_BYTES, SET_ROWS, CELL_CHARS, MATERIAL_BYTES = 5_000_000, 2_000, 20_000, 1_000_000
NO_MODEL = "The app was started without a model command. Importing, reviewing and exporting work."
STALE = "Refresh the workbench and review this change again."
PENDING = "A proposed version waits for you. Apply it or discard it first."
NOT_THE_PROPOSAL = "The proposed version comes with its own change. Apply the proposal as it is, or discard it."
NO_PROPOSAL = "There is no proposed version to apply."
SET_ASIDE = "You judged this example again after this note, so the note was set aside."
RESERVED = ("kind", "id", "text", "cites", "origin", "born", "answer check", "points", "mentions")

# ---------------------------------------------------------------- the canned topic

AXES = (
    s.Axis(name="difficulty", values=("easy", "medium", "hard")),
    s.Axis(name="area", values=("on-court rules", "salary cap", "trades and contracts", "league history")),
)
PLAN = s.Plan(
    task="Answer one question about NBA rules or the salary cap the way a league-office expert would.",
    input_style="One question that a front-office analyst or a serious fan would ask. No trivia about single games.",
    answer_style="A short correct answer, then the two or three facts a correct answer must state. Rules as of the 2023 agreement.",
    axes=AXES,
)
SEASON = s.Check(
    name="names_the_season", bad="no", born=1,
    question="If the question is about a number that changes from season to season, does it name the season?",
)  # fmt: skip

# (title, question, answer, grading points, difficulty, area, names its season). The two numbers index AXES.
BANK = (
    ("Shot clock length", "How long does a team have to attempt a shot after it gains possession?",
     "24 seconds. The shot must leave the shooter's hand before the clock runs out and then touch the rim.", ("24 seconds", "The ball must touch the rim"), 0, 0, True),
    ("Fouling out", "How many personal fouls does a player get before he is disqualified?",
     "Six. A player is disqualified on his sixth personal foul.", ("Six personal fouls",), 0, 0, True),
    ("Shot clock after an offensive rebound", "A shot hits the rim and the offense gets the rebound. What does the shot clock show?",
     "It resets to 14 seconds, not 24.", ("14 seconds", "Only when the offense keeps the ball"), 1, 0, True),
    ("Coach's challenge", "What can a head coach challenge, and what does a failed challenge cost?",
     "A called foul, an out-of-bounds call, or a goaltending or basket interference call. The team needs a timeout to challenge, and a failed challenge costs that timeout.",
     ("Called foul, out of bounds, goaltending or basket interference", "Needs a timeout", "A failed challenge loses the timeout"), 2, 0, True),
    ("Eight-second rule", "How long does a team have to bring the ball across the midcourt line?",
     "Eight seconds from the moment it gains control in the backcourt.", ("Eight seconds",), 0, 0, True),
    ("Luxury tax", "What is the luxury tax?",
     "A payment a team makes to the league when its team salary is above the tax level at the end of the season. The rate rises with each bracket above the level.",
     ("Paid on salary above the tax level", "The rate rises by bracket"), 0, 1, True),
    ("Second apron start", "When did the second apron take effect?",
     "The second apron took effect in the 2021-22 season.", ("Names the season",), 1, 1, True),
    ("Salary cap in 2023-24", "What was the salary cap for the 2023-24 season?",
     "About 136 million dollars.", ("About 136 million dollars", "Names the 2023-24 season"), 1, 1, True),
    ("Team salary above the cap", "Can a team be over the salary cap?",
     "Yes. The cap is soft. A team can go over it with exceptions such as the mid-level exception and Bird rights.", ("The cap is soft", "Names one exception"), 0, 1, True),
    ("First apron limits", "What can a team above the first apron not do in a trade?",
     "It cannot take back more salary than it sends out.", ("No extra salary in a trade",), 2, 1, True),
    ("Rookie scale length", "How long is a first-round pick's rookie contract?",
     "Four years. The first two are guaranteed and the team holds options on years three and four.", ("Four years", "Team options on years three and four"), 1, 2, True),
    ("Two-way contracts", "How many players on two-way contracts can a team have?",
     "Three, since the 2023 agreement.", ("Three",), 1, 2, True),
    ("Sign-and-trade", "What is a sign-and-trade?",
     "A team re-signs its own free agent and trades him at once to another team. The contract must run for at least three years.",
     ("Its own free agent", "Traded at once", "At least three years"), 2, 2, True),
    ("Three-point line", "Which season did the NBA add the three-point line?", "The 1979-80 season.", ("1979-80",), 0, 3, True),
    ("Shot clock history", "When did the NBA adopt the shot clock?", "In the 1954-55 season.", ("1954-55",), 0, 3, True),
    ("Scoring leader", "Who led the league in points per game?", "Joel Embiid, with 33.1 points per game.", ("Names the player", "Gives the average"), 1, 3, False),
    ("Tax level", "How far above the salary cap is the luxury tax level?", "The tax level was about 165 million dollars.", ("Gives the tax level",), 1, 1, False),
)
MORE = (
    ("Hand-checking", "Which rule change in the 2004-05 season opened up perimeter scoring, and why?",
     "The league began to call hand-checking strictly. A defender could no longer keep a hand or forearm on the ball handler, so guards could drive more freely.",
     ("Hand-checking called strictly", "Why it helped the ball handler"), 2, 3, True),
    ("Mid-level exception", "What is the mid-level exception?",
     "An exception that lets a team over the cap sign a free agent up to a set salary each season.", ("For teams over the cap", "A set salary each season"), 0, 1, True),
    ("Bird rights", "What are Bird rights?",
     "The right of a team to go over the cap to re-sign its own free agent who has played three seasons without changing teams as a free agent.",
     ("Go over the cap for its own free agent", "Three seasons"), 1, 1, True),
    ("Designated veteran contract", "Who can sign a designated veteran contract?",
     "A player with seven or eight years of service who meets an award test, with the team that drafted him or traded for him on his rookie contract. It can start at 35 percent of the cap.",
     ("Seven or eight years of service", "An award test", "Up to 35 percent of the cap"), 2, 1, True),
    ("Stretch provision", "What does the stretch provision do?",
     "It lets a team waive a player and spread his remaining salary over twice the remaining years plus one.", ("Waive and spread", "Twice the years plus one"), 2, 1, True),
    ("Hard cap triggers", "Name one move that hard-caps a team at the first apron.",
     "Taking in a player in a sign-and-trade, or using the non-taxpayer mid-level exception.", ("Names one trigger",), 2, 1, True),
    ("Minimum team salary", "What is the minimum team salary?",
     "90 percent of the salary cap. Since the 2023 agreement a team must reach it by the first day of the regular season.", ("90 percent of the cap",), 1, 1, True),
)
LEFT_OUT = {21: "near-duplicate", 26: "answer check disagreed"}
SAME_FACT = 30
"""This written row is held out because it tests the same fact as the first row."""
DETAIL = {
    "near-duplicate": "It asks almost the same thing as another example in the set.",
    "answer check disagreed": "A second read of your material gave a different answer.",
}
SAME_FACT_DETAIL = "Another example already tests this fact. Keep it if you want both."
LEADS = ("", "A fan asks: ", "On a broadcast an analyst is asked: ", "A front-office intern asks: ", "In a rules quiz: ")
FIXED = {
    "The second apron took effect in the 2021-22 season.":
        "The second apron took effect in the 2023-24 season, the first season of the 2023 agreement. Most of its roster limits began a year later.",
}  # fmt: skip


@dataclass(frozen=True)
class Row:
    """One example. Its id is its text."""

    title: str
    input: str
    answer: str
    points: tuple[str, ...] = ()
    tags: dict[str, str] = field(default_factory=dict)
    checks: dict[str, str] = field(default_factory=dict)
    why: str = ""
    origin: str = "generated"
    season: bool = True
    named: str = ""
    """`sheet.edited_id`: the id of typed text when another row already holds the hash of that text."""

    @property
    def id(self) -> str:
        return self.named or "x-" + hashlib.sha256(json.dumps([self.input, self.answer, self.points]).encode()).hexdigest()[:12]

    @property
    def case(self) -> str:
        return f"case:{self.id}"

    @property
    def claim(self) -> str:
        return f"claim:{self.id}/a"

    def view(self) -> s.ExampleView:
        return s.ExampleView(key=self.case, title=self.title, input=self.input, answer=self.answer, points=self.points, tags=self.tags)


def written(bank: tuple, n: int, axes: tuple[s.Axis, ...], skip: int = 0) -> list[Row]:
    """`n` rows from a bank. Past its end the same questions come again behind a lead-in, so every text differs."""
    rows = []
    for at in range(skip, skip + n):
        title, question, answer, points, *where, season = bank[at % len(bank)]
        lead = LEADS[at // len(bank) % len(LEADS)]
        lap = at // (len(bank) * len(LEADS))
        tags = {axis.name: axis.values[index % len(axis.values)] for axis, index in zip(axes, where)}
        rows.append(Row(
            title=title + (f" ({lead[:-2].lower()})" if lead else "") + (f" {lap + 1}" if lap else ""),
            input=lead + question + (f" (set {lap + 1})" if lap else ""), answer=answer, points=points, tags=tags, season=season,
        ))  # fmt: skip
    return rows


# ---------------------------------------------------------------- a pool, and a small imitation of the core

ABSENT = m.Outcome(decision="out", by="mined")
WAITS = "This lesson would change nothing now. It waits until an example matches it."
DERIVED = ("origin", "answer check", "points")
LABELS = {"origin": "source", "born": "added in version", "points": "grading points"}


def label(name: str) -> str:
    """The engine words a facet by its label. A tag is its own label, and a derived facet gets a name a person would use."""
    return LABELS.get(name, name)


@dataclass(frozen=True)
class Pool:
    fingerprint: str
    rows: tuple[Row, ...]
    axes: tuple[s.Axis, ...]
    checks: tuple[s.Check, ...]
    items: dict[str, m.Item]
    facets: dict[m.ItemKind, tuple[m.Facet, ...]]


def pool_of(rows: tuple[Row, ...], axes: tuple[s.Axis, ...], checks: tuple[s.Check, ...]) -> Pool:
    items: dict[str, m.Item] = {}
    for row in rows:
        items[row.case] = m.Item(
            key=row.case, kind="case", episode_id=row.id, card=row.case, claim_keys=(row.claim,), mined="in", mined_why="",
            can_include=True, facets={}, view=m.ItemView(heading=row.title, input=row.input),
        )  # fmt: skip
        texts = {"answer": row.answer}
        if row.points:
            texts["grading points"] = "\n".join(f"- {point}" for point in row.points)
        if row.why:
            texts["left out because"] = DETAIL.get(row.why, SAME_FACT_DETAIL if row.why.startswith("Tests the same fact") else row.why)
        derived = {"origin": row.origin, "answer check": "disagreed" if row.why == "answer check disagreed" else "agreed", "points": str(len(row.points))}
        items[row.claim] = m.Item(
            key=row.claim, kind="claim", episode_id=row.id, card=row.case, holders=(row.case,), mined="out" if row.why else "in",
            mined_why=row.why, can_include=True, facets={**row.tags, **row.checks, **derived},
            view=m.ItemView(heading=f"Answer · {row.title}", texts=texts),
        )  # fmt: skip
    seen: dict[str, list[str]] = {}
    for row in rows:
        for name in DERIVED:
            value = items[row.claim].facets[name]
            if value not in seen.setdefault(name, []):
                seen[name].append(value)
    answer = (
        *(m.Facet(name=axis.name, label=label(axis.name), values=axis.values, editable=True) for axis in axes),
        *(m.Facet(name=check.name, label=label(check.name), values=("yes", "no")) for check in checks),
        *(m.Facet(name=name, label=label(name), values=tuple(values)) for name, values in seen.items() if len(values) > 1),
    )
    digest = hashlib.sha256(json.dumps([[row.id, row.tags, row.checks, row.why] for row in rows], sort_keys=True).encode()).hexdigest()
    return Pool(fingerprint=digest, rows=rows, axes=axes, checks=checks, items=items, facets={"case": (), "claim": answer, "draft": ()})


def matches(rule: m.Rule, item: m.Item) -> bool:
    return item.kind == rule.kind and all(item.facets.get(term.facet) in term.values for term in rule.when)


def changed(item: m.Item, edits: dict[str, str]) -> dict[str, str]:
    return {name: value for name, value in edits.items() if item.facets.get(name) != value}


def outcomes(pool: Pool, judged: dict[str, m.Judged], rules: list[m.Rule]) -> dict[str, m.Outcome]:
    out: dict[str, m.Outcome] = {}
    for key, item in pool.items.items():
        if item.kind != "claim":
            continue
        hits = [rule for rule in rules if matches(rule, item)]
        leaving = sorted(rule.id for rule in hits if rule.effect == "out")
        editing = [rule for rule in hits if rule.effect == "edit" and changed(item, rule.edits)]
        if key in judged:
            call = judged[key].judgement
            out[key] = m.Outcome(decision=call.decision, edits=changed(item, call.edits), by="judgement")
        elif item.mined == "out":
            out[key] = ABSENT
        elif leaving:
            out[key] = m.Outcome(decision="out", by=f"rule:{leaving[0]}")
        elif editing:
            edits = {name: value for rule in editing for name, value in changed(item, rule.edits).items()}
            out[key] = m.Outcome(decision="in", edits=edits, by=f"rule:{min(rule.id for rule in editing)}")
        else:
            out[key] = m.Outcome(decision="in", by="mined")
    for key, item in pool.items.items():
        if item.kind != "case":
            continue
        if not any(out[claim].decision == "in" for claim in item.claim_keys):
            out[key] = m.Outcome(decision="out", by="empty")
        elif key in judged:
            out[key] = m.Outcome(decision=judged[key].judgement.decision, by="judgement")
        else:
            out[key] = m.Outcome(decision="in", by="mined")
    return out


def shipped(pool: Pool, out: dict[str, m.Outcome]) -> set[str]:
    cases = {key for key, item in pool.items.items() if item.kind == "case" and out[key].decision == "in"}
    return cases | {key for key, item in pool.items.items() if item.kind == "claim" and out[key].decision == "in" and item.card in cases}


def counts(ships: set[str]) -> tuple[int, int]:
    cases = sum(1 for key in ships if key.startswith("case:"))
    return cases, len(ships) - cases


def flips(old: Pool, a: dict[str, m.Outcome], new: Pool, b: dict[str, m.Outcome]) -> tuple[m.Flip, ...]:
    """`core.compare_pools`: an item absent from one pool is outside that set."""
    left, right = shipped(old, a), shipped(new, b)
    return tuple(
        m.Flip(key=key, heading=item.view.heading, before=a.get(key, ABSENT), after=b.get(key, ABSENT), ships=(key in left, key in right))
        for key, item in (old.items | new.items).items()
        if (a.get(key, ABSENT), key in left) != (b.get(key, ABSENT), key in right)
    )  # fmt: skip


def make_rule(when: dict[str, str], because: str, edits: dict[str, str] | None = None) -> m.Rule:
    terms = tuple(m.Term(facet=facet, values=(value,)) for facet, value in sorted(when.items()))
    effect = "edit" if edits else "out"
    digest = hashlib.sha256(json.dumps(["claim", sorted(when.items()), effect, edits or {}], sort_keys=True).encode()).hexdigest()
    return m.Rule(id=f"r-{digest[:10]}", kind="claim", when=terms, effect=effect, edits=edits or {}, because=because)


def rule_say(rule: m.Rule) -> str:
    where = " and ".join(f"{label(term.facet)} is {' or '.join(term.values)}" for term in rule.when)
    if rule.effect == "out":
        return f"Leave out every answer where {where}"
    return f"Set {' and '.join(f'{label(name)} to {value}' for name, value in rule.edits.items())} on every answer where {where}"


def now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def summary(change: m.Change) -> str:
    """The words of `session._summary`."""
    said = [
        f"{n} {noun}{'s' if n != 1 else ''}"
        for n, noun in ((len(change.judgements), "judgement"), (len(change.add_rules), "new rule"), (len(change.retire_rules), "retired rule"), (len(change.requests), "request"))
        if n
    ]  # fmt: skip
    return ", ".join(said + ["Rebased on the new run"] * bool(change.rebase) + ["Exported"] * change.export)


class Engine:
    """The workbench of one project: a pool and the log folded over it."""

    def __init__(self, name: str, pool: Pool) -> None:
        self.name, self.pool = name, pool
        self.seq = self.version = self.reviews = 0
        self.judged: dict[str, m.Judged] = {}
        self.rules: dict[str, tuple[m.Rule, int]] = {}
        self.notes: list[tuple[int, int, m.Request]] = []
        self.log: list[tuple[int, int, m.Change]] = []
        """Every change with its seq and the version it was made on, oldest first."""
        self.changes: dict[str, tuple[m.Change, m.Receipt]] = {}
        self.pending: Pool | None = None
        self.fresh: list[str] = []
        self.replaced: set[str] = set()
        """Ids of examples that a landing replaced. The studio leaves such a row out by default, so the
        landing's own "out" on it is not a one-off of the expert."""
        self.snapshots = {0: (pool, self.out())}
        cases, claims = counts(shipped(pool, self.out()))
        self.versions = [m.VersionInfo(version=0, seq=0, at=None, reviewer="", summary="Mined set", cases_in=cases, claims_in=claims, trust=0.0)]

    def active(self) -> list[m.Rule]:
        return [rule for rule, _ in self.rules.values()]

    def out(self) -> dict[str, m.Outcome]:
        return outcomes(self.pool, self.judged, self.active())

    def after(self, change: m.Change, at: datetime) -> tuple[dict[str, m.Judged], dict[str, tuple[m.Rule, int]]]:
        judged = dict(self.judged)
        rules = {rule_id: held for rule_id, held in self.rules.items() if rule_id not in change.retire_rules}
        for call in change.judgements:
            judged[call.item] = m.Judged(judgement=call, seq=self.seq + 1, on_version=self.version, reviewer=REVIEWER, at=at)
        for rule in change.add_rules:
            rules[rule.id] = (rule, self.seq + 1)
        return judged, rules

    def row(self, pool: Pool, key: str, out: dict[str, m.Outcome], ships: set[str]) -> m.Row:
        item = pool.items[key]
        return m.Row(key=key, kind=item.kind, heading=item.view.heading, outcome=out[key], facets=item.facets, card=item.card, ships=key in ships)

    def exceptions(self, rule: m.Rule, pool: Pool, judged: dict[str, m.Judged], out: dict[str, m.Outcome]) -> tuple[m.RuleException, ...]:
        ships = shipped(pool, out)
        return tuple(
            m.RuleException(row=self.row(pool, key, out, ships), rule=rule.id, judged=held.judgement, seq=held.seq, on_version=held.on_version, at=held.at, reviewer=held.reviewer)
            for key, held in judged.items()
            if key in pool.items and rule.effect == "out" and held.judgement.decision == "in" and matches(rule, pool.items[key])
        )  # fmt: skip

    def agreeing(self, rule: m.Rule) -> int:
        return sum(1 for key, held in self.judged.items() if rule.effect == "out" and held.judgement.decision == "out" and matches(rule, self.pool.items[key]))

    def diff(self, change: m.Change) -> m.Diff:
        before = self.out()
        judged, rules = self.after(change, now())
        active = [rule for rule, _ in rules.values()]
        pool = self.pending if change.rebase and self.pending else self.pool
        after = outcomes(pool, judged, active)
        known = {(rule.id, e.row.key) for rule in self.active() for e in self.exceptions(rule, self.pool, self.judged, before)}
        fresh = tuple(
            e for rule in active for e in self.exceptions(rule, pool, judged, after)
            if (rule.id, e.row.key) not in known or self.judged.get(e.row.key) != judged[e.row.key]
        )  # fmt: skip
        (cases, claims), (new_cases, new_claims) = counts(shipped(self.pool, before)), counts(shipped(pool, after))
        return m.Diff(
            base=self.seq, flips=flips(self.pool, before, pool, after), cases_in=(cases, new_cases), claims_in=(claims, new_claims),
            exceptions=fresh, rebase=pool.fingerprint if change.rebase else None,
        )  # fmt: skip

    def moved(self, diff: m.Diff) -> list[m.Flip]:
        """The unjudged items whose decision, corrections or place in the set differ."""
        return [f for f in diff.flips if f.key not in self.judged and ((f.before.decision, f.before.edits, f.ships[0]) != (f.after.decision, f.after.edits, f.ships[1]))]

    def refusal(self, change: m.Change) -> m.Refusal | None:
        if change.base != self.seq:
            return m.Refusal(reason="stale", say=STALE)
        if change.rebase and not (self.pending and change.rebase == self.pending.fingerprint):
            return m.Refusal(reason="invalid", say="That is not the version the workbench has ready.")
        pool = self.pending if change.rebase else self.pool
        for call in change.judgements:
            if call.item not in pool.items:
                return m.Refusal(reason="unknown_item", say="That item is not in this set.", items=(call.item,))
            held = self.judged.get(call.item)
            if held and call.revises != held.seq:
                return m.Refusal(reason="revision", say="This item already has a judgement. Confirm that you want to replace it.", items=(call.item,))
        if change.add_rules and not change.rebase and not self.moved(self.diff(change)):
            return m.Refusal(reason="no_effect", say="This rule would change nothing now.")
        return None

    def preview(self, change: m.Change) -> m.Diff:
        return self.diff(change).model_copy(update={"refused": self.refusal(change)})

    def propose(self, say: str, **parts) -> m.Proposal | None:
        change = m.Change(id="", base=self.seq, **parts)
        name = hashlib.sha256(json.dumps(change.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()[:20]
        change = change.model_copy(update={"id": f"change-{name}"})
        if self.refusal(change):
            return None
        diff = self.diff(change)
        keys = [flip.key for flip in self.moved(diff)]
        out = self.out()
        ships = shipped(self.pool, out)
        kept = [flip.key in self.judged for flip in diff.flips if flip.after.by == "empty" and flip.before.decision == "in"]
        return m.Proposal(
            id=f"p-{name}", say=say, change=change, flips=len(keys),
            cases_emptied=kept.count(False), kept_emptied=kept.count(True),
            cases_returned=sum(1 for flip in diff.flips if flip.key in keys and flip.before.by == "empty" and flip.after.decision == "in"),
            confirms=sum(self.agreeing(rule) for rule in change.add_rules), exceptions=diff.exceptions,
            sample=tuple(self.row(self.pool, key, out, ships) for key in keys[:5]),
        )  # fmt: skip

    def ladder(self, call: m.Judgement) -> tuple[m.Proposal, ...]:
        item = self.pool.items[call.item]
        tags = [axis.name for axis in self.pool.axes if axis.name in item.facets]
        if not tags or (call.decision == "in" and not call.edits):
            return ()
        rungs: list[m.Proposal] = []
        for names in dict.fromkeys((tuple(tags), tuple(tags[:1]))):
            rule = make_rule({name: item.facets[name] for name in names}, call.text, dict(call.edits) or None)
            rung = self.propose(rule_say(rule), add_rules=(rule,))
            if rung and rung.flips and not (rungs and rungs[-1].flips == rung.flips):
                rungs.append(rung)
        return tuple(rungs)

    def commit(self, change: m.Change) -> m.Receipt:
        if change.id in self.changes:
            first, receipt = self.changes[change.id]
            if first != change:
                raise m.Refused(m.Refusal(reason="stale", say=STALE))
            return receipt
        refusal = self.refusal(change)
        if refusal:
            raise m.Refused(refusal)
        at = now()
        diff = self.diff(change)
        self.judged, self.rules = self.after(change, at)
        self.notes += [(self.seq + 1, self.version, request) for request in change.requests]
        self.log.append((self.seq + 1, self.version, change))
        self.seq += 1
        self.reviews += bool(change.judgements)
        if change.rebase:
            self.install()
        if change.rebase or any(f.ships[0] != f.ships[1] or f.before.edits != f.after.edits for f in diff.flips):
            self.version += 1
            self.snapshots[self.version] = (self.pool, self.out())
            health = self.health()
            self.versions.append(m.VersionInfo(
                version=self.version, seq=self.seq, at=at, reviewer=REVIEWER, summary=summary(change),
                cases_in=health.cases_in, claims_in=health.claims_in, trust=health.trust,
            ))  # fmt: skip
        answers = [call for call in change.judgements if call.item.startswith("claim:")]
        receipt = m.Receipt(
            seq=self.seq, version=self.version, diff=diff, health=self.health(),
            suggestions=self.ladder(answers[0]) if len(answers) == 1 and not change.rebase else (), export=self.export() if change.export else None,
        )  # fmt: skip
        self.changes[change.id] = (change, receipt)
        return receipt

    def install(self) -> None:
        """The proposed pool becomes the pool. Its new examples are reviewed first."""
        born = {key for key in self.pending.items if key not in self.pool.items and key.startswith("case:")}
        self.pool, self.pending = self.pending, None
        self.fresh = [key for key in self.pool.items if key in born]
        self.snapshots[self.version] = (self.pool, self.out())

    def export(self) -> m.ExportInfo:
        cases, claims = counts(shipped(self.pool, self.out()))
        out_dir = f"~/evalstudio/projects/{self.name}/workbench/exports/v{self.version}"
        return m.ExportInfo(dir=out_dir, files={name: f"{out_dir}/{name}" for name in ("examples.jsonl", "examples.csv", "dataset.json")}, cases=cases, claims=claims, listed=claims)

    # ------------------------------------------------------------ read models

    def one_offs(self) -> tuple[m.OneOffs, ...]:
        out, plain = self.out(), outcomes(self.pool, {}, self.active())
        ships = shipped(self.pool, out)
        groups: dict[str, list[m.Row]] = {}
        for key, held in self.judged.items():
            if self.pool.items[key].episode_id in self.replaced:
                continue
            if (out[key].decision, out[key].edits) != (plain[key].decision, plain[key].edits):
                groups.setdefault(held.judgement.text, []).append(self.row(self.pool, key, out, ships))
        return tuple(m.OneOffs(reason=reason, rows=tuple(rows)) for reason, rows in groups.items())

    def health(self) -> m.Health:
        out = self.out()
        cases, claims = counts(shipped(self.pool, out))
        whole = sum(1 for key, item in self.pool.items.items() if item.kind == "case" and out[key].decision == "in" and all(k in self.judged for k in (key, *item.claim_keys)))
        trust = round(min(1.0, 0.7 + 0.03 * self.reviews), 2)
        return m.Health(
            trust=trust, ready=trust >= m.TRUST_TARGET, cases_in=cases, claims_in=claims, judged=whole,
            spot=m.Sample(n=self.reviews, yes=self.reviews), missed=m.Sample(n=0, yes=0), rules=len(self.rules),
            special_cases=sum(len(group.rows) for group in self.one_offs()), contested=0, waiting=0, requests=len(self.notes),
        )  # fmt: skip

    def state(self) -> m.StateView:
        reasons: dict[str, int] = {}
        for row in self.pool.rows:
            if row.why:
                reasons[row.why] = reasons.get(row.why, 0) + 1
        left_out = sum(reasons.values())
        return m.StateView(
            run=self.name, spec_name="", reviewer=REVIEWER, seq=self.seq, version=self.version, health=self.health(), facets=self.pool.facets,
            funnel={"episodes": len(self.pool.rows), "admitted": len(self.pool.rows) - left_out, "rejected": left_out, **reasons},
            rebase=self.diff(m.Change(id="", base=self.seq, rebase=self.pending.fingerprint)) if self.pending else None,
        )  # fmt: skip

    def part(self, key: str, out: dict[str, m.Outcome], ships: set[str]) -> m.Part:
        item = self.pool.items[key]
        editable = {facet.name: facet.values for facet in self.pool.facets[item.kind] if facet.editable}
        return m.Part(
            key=key, kind=item.kind, outcome=out[key], mined=m.Mined(decision=item.mined, why=item.mined_why), judged=self.judged.get(key),
            view=item.view, fields={name: out[key].edits.get(name, item.facets.get(name, "")) for name in editable}, editable=editable,
            chips=tuple(
                m.Chip(term=m.Term(facet=facet.name, values=(item.facets[facet.name],)), say=f"{facet.label} is {item.facets[facet.name]}")
                for facet in self.pool.facets[item.kind] if facet.name in item.facets
            ),
            ships=key in ships,
        )  # fmt: skip

    def card(self, key: str, lane: m.Lane = "direct", why: str = "You opened this item.") -> m.Card:
        home = self.pool.items[self.pool.items[key].card]
        out = self.out()
        ships = shipped(self.pool, out)
        return m.Card(key=home.key, lane=lane, why=why, title=home.view.heading, input=home.view.input, parts=tuple(self.part(k, out, ships) for k in (home.key, *home.claim_keys)))

    def batch(self, k: int, skip: tuple[str, ...]) -> m.Batch:
        out = self.out()
        picked: dict[str, tuple[m.Lane, str]] = {}

        def take(case: str, lane: m.Lane, why: str) -> None:
            if case not in skip and case not in picked and len(picked) < k:
                picked[case] = (lane, why)

        answers = [(item.card, key) for key, item in self.pool.items.items() if item.kind == "claim" and key not in self.judged]
        for case in self.fresh:
            if self.pool.items[case].claim_keys[0] not in self.judged:
                take(case, "audit", "Check the new mining result.")
        for case, key in answers[:]:
            if out[key].by.startswith("rule:") and sum(1 for lane, _ in picked.values() if lane == "audit") < 2:
                take(case, "audit", f"Check this rule. {rule_say(self.rules[out[key].by[5:]][0])}")
        for case, key in answers:
            if self.pool.items[key].mined == "out" and not any(lane == "leftout" for lane, _ in picked.values()):
                take(case, "leftout", self.pool.items[key].mined_why)
        spot = [case for case, key in answers if out[case].decision == "in"]
        spot += [key for key, item in self.pool.items.items() if item.kind == "case" and out[key].decision == "in" and key not in self.judged]
        for case in sorted(dict.fromkeys(spot), key=lambda key: hashlib.sha256((self.pool.fingerprint + key).encode()).digest()):
            take(case, "spot", "Random check of the set.")
        order = ("audit", "cover", "spot", "leftout", "direct")
        cards = sorted(picked.items(), key=lambda entry: order.index(entry[1][0]))
        return m.Batch(seq=self.seq, version=self.version, health=self.health(), cards=tuple(self.card(case, lane, why) for case, (lane, why) in cards))

    def page(self, query: dict[str, list[str]]) -> m.Page:
        def one(name: str) -> str:
            return query.get(name, [""])[-1]

        out = self.out()
        ships = shipped(self.pool, out)
        needle = one("q").lower()
        wanted = [(name.removeprefix("f."), values) for name, values in query.items() if name.startswith("f.")]
        keep = [
            row for row in (self.row(self.pool, key, out, ships) for key in self.pool.items)
            if (not one("kind") or row.kind == one("kind"))
            and (not one("decision") or row.outcome.decision == one("decision"))
            and (not one("by") or row.outcome.by.split(":")[0] == one("by"))
            and (not needle or needle in row.heading.lower() or any(needle in text.lower() for text in self.pool.items[row.key].view.texts.values()))
            and all(row.facets.get(name) in values for name, values in wanted)
        ]  # fmt: skip
        offset, limit = int(one("offset") or 0), int(one("limit") or 50)
        return m.Page(total=len(keep), rows=tuple(keep[offset : offset + limit]))

    def policy(self) -> m.Policy:
        out = self.out()
        return m.Policy(
            rules=tuple(
                m.RuleView(
                    rule=rule, say=rule_say(rule), decides=sum(1 for o in out.values() if o.by == f"rule:{rule.id}"), confirms=self.agreeing(rule),
                    exceptions=self.exceptions(rule, self.pool, self.judged, out), added_seq=seq, added_by=REVIEWER,
                )
                for rule, seq in self.rules.values()
            ),
            one_offs=self.one_offs(), requests=tuple(request for _, _, request in self.notes),
        )  # fmt: skip

    def version_diff(self, old: int, new: int) -> m.Diff:
        (a_pool, a), (b_pool, b) = self.snapshots[old], self.snapshots[new]
        (cases, claims), (new_cases, new_claims) = counts(shipped(a_pool, a)), counts(shipped(b_pool, b))
        moved = a_pool.fingerprint != b_pool.fingerprint
        return m.Diff(base=self.seq, flips=flips(a_pool, a, b_pool, b), cases_in=(cases, new_cases), claims_in=(claims, new_claims), rebase=b_pool.fingerprint if moved else None)


# ---------------------------------------------------------------- the studio: files, jobs, proposals


class Sorry(Exception):
    """A refusal of a studio route: a status and one sentence for the expert."""

    def __init__(self, status: int, say: str) -> None:
        super().__init__(say)
        self.status, self.say = status, say


ROLE_NAMES: dict[s.ColumnRole, tuple[str, ...]] = {
    "input": ("input", "question", "prompt"),
    "answer": ("answer", "reference", "expected", "output"),
    "points": ("points", "rubric", "criteria"),
    "title": ("title",),
}


def records(name: str, text: str) -> list[dict[str, str]]:
    kind = Path(name).suffix.lower()
    try:
        if kind == ".csv":
            found = list(csv.DictReader(io.StringIO(text)))
        elif kind == ".jsonl":
            found = [json.loads(line) for line in text.splitlines() if line.strip()]
        elif kind == ".json":
            found = json.loads(text)
        else:
            raise Sorry(422, "An eval set must be a .csv, .json or .jsonl file.")
    except (ValueError, csv.Error) as error:
        raise Sorry(422, f"{name} could not be read: {error}.") from None
    if not isinstance(found, list) or not all(isinstance(entry, dict) for entry in found):
        raise Sorry(422, f"{name} must hold one object for each example.")
    return [{str(key): "" if value is None else value if isinstance(value, str) else json.dumps(value) for key, value in entry.items() if key} for entry in found]


def guess(columns: dict[str, list[str]]) -> dict[str, s.ColumnRole]:
    """`store.guess`: each of the four named uses goes to the first column whose name says it, and a column with a few short values is a tag."""
    roles: dict[str, s.ColumnRole] = {}
    names = {column: re.sub(r"[^a-z]+", " ", column.lower()).strip() for column in columns}
    for role, words in ROLE_NAMES.items():
        free = [column for column in columns if column not in roles]
        exact = [column for column in free if names[column] in words]
        partial = [column for column in free if any(word in names[column].split() for word in words)]
        loose = [column for column in free if any(word in names[column] for word in words)]
        for column in (exact or partial or loose)[:1]:
            roles[column] = role
    for column, values in columns.items():
        if column in roles:
            continue
        distinct = {value for value in values if value.strip()}
        short = all(len(value) <= 40 and "\n" not in value for value in distinct)
        roles[column] = "tag" if column.lower() not in ("revision", *RESERVED) and 2 <= len(distinct) <= s.MAX_VALUES and short else "ignore"
    return roles


def digest_of(text: str, roles: dict[str, s.ColumnRole]) -> str:
    """A set file read with other column uses is another file to import."""
    return hashlib.sha256(json.dumps([text, sorted(roles.items())]).encode()).hexdigest()[:16]


def read_set(upload: s.Upload) -> tuple[s.FileView, tuple[Row, ...], str]:
    """`store.parse_set`: the file's view, its usable rows, and its digest."""
    if len(upload.text.encode()) > SET_BYTES:
        raise Sorry(422, f"{upload.name} is over 5 MB. Split it into smaller files.")
    found = records(upload.name, upload.text)
    if len(found) > SET_ROWS:
        raise Sorry(422, f"{upload.name} has {len(found)} rows. An eval set file can hold at most {SET_ROWS}.")
    columns: dict[str, list[str]] = {}
    for entry in found:
        for name, value in entry.items():
            if len(value) > CELL_CHARS:
                raise Sorry(422, f"{upload.name} has a cell of {len(value)} characters in {name}. A cell can hold at most {CELL_CHARS}.")
            columns.setdefault(name, []).append(value)
    roles = {**guess(columns), **{name: role for name, role in upload.mapping.items() if name in columns}}
    # The last column with a use holds it, as in the studio.
    by_role = {role: name for name, role in roles.items() if role not in ("tag", "ignore")}

    def cell(entry: dict[str, str], role: s.ColumnRole) -> str:
        return entry.get(by_role.get(role, ""), "").strip()

    rows, problems = [], []
    for n, entry in enumerate(found, 1):
        if "input" not in by_role:
            break
        question, answer = cell(entry, "input"), cell(entry, "answer")
        points = tuple(point.strip() for point in re.split(r"[;\n]", cell(entry, "points")) if point.strip())
        if not question:
            problems.append(f"Row {n} has no question, so it is left out.")
            continue
        if not (answer or points):
            problems.append(f"Row {n} has no answer and no grading points, so it is left out.")
            continue
        tags = {name: entry.get(name, "").strip() for name in columns if roles[name] == "tag" and name not in RESERVED and entry.get(name, "").strip()}
        rows.append(Row(title=cell(entry, "title") or question[:60], input=question, answer=answer, points=points, tags=tags, origin="imported", season=bool(re.search(r"\b(19|20)\d\d\b", question))))
    if "input" not in by_role:
        problems.append("No column looks like the question. Choose the column that holds it.")
    if len(problems) > 20:
        problems = [*problems[:20], f"And {len(problems) - 20} more rows are left out."]
    problems += [f"The column {name} cannot be a tag, because the workbench uses that name. Rename the column." for name, role in roles.items() if role == "tag" and name in RESERVED]
    # Each column is sampled on its own: its first three cells that hold something.
    shown = tuple(s.ColumnView(name=name, role=roles[name], sample=tuple(value[:120] for value in values if value.strip())[:3]) for name, values in columns.items())
    file_id = "s" + hashlib.sha256(upload.name.encode()).hexdigest()[:8]
    view = s.FileView(id=file_id, role="set", name=upload.name, chars=len(upload.text), rows=len(rows), columns=shown, problems=tuple(problems))
    return view, tuple(rows), digest_of(upload.text, roles)


@dataclass
class Job:
    """A scripted run. Nothing happens in it: its state is worked out from the clock."""

    id: str
    kind: s.JobKind
    steps: tuple[tuple[str, int, float, float], ...]
    """say, of, and the shares of the run between which the step moves."""
    seconds: float
    started: datetime
    done: str
    fails: bool = False
    stopped: s.JobState | None = None
    stopped_say: str = "Stopped. Nothing was changed."
    notes: tuple[tuple[s.NoteRef, bool], ...] = ()
    """The notes the job was started with, each with whether it stands."""
    read_through: int = 0
    """The newest change whose notes this job read."""
    rows: tuple[Row, ...] = ()
    """What the model wrote."""
    incoming: tuple[Row, ...] = ()
    """The rows of the set files that were not in the set when the job started."""
    files: tuple[str, ...] = ()
    """The digests of those files."""
    written: int = 0
    left_out: int = 0

    def share(self) -> float:
        return min(1.0, (datetime.now(timezone.utc) - self.started).total_seconds() / self.seconds)

    def state(self) -> s.JobState:
        if self.stopped:
            return self.stopped
        if self.fails:
            return "failed" if self.share() >= 0.5 else "running"
        return "ready" if self.share() >= 1.0 else "running"

    def view(self) -> s.JobView:
        state = self.state()
        share = 0.5 if state == "failed" else self.share()
        steps = tuple(s.Step(say=say, of=of, done=round(of * min(1.0, max(0.0, (share - a) / (b - a))))) for say, of, a, b in self.steps)
        error = "The model command stopped with an error. Run it again. What was already written is kept." if state == "failed" else ""
        say = {
            "running": " ".join(f"{step.say} {step.done} of {step.of}." for step in steps) or "Starting.",
            "ready": self.done, "used": self.done, "failed": error, "interrupted": "The app stopped while this was running.", "cancelled": self.stopped_say,
        }[state]  # fmt: skip
        finished = None if state == "running" else now()
        ended = state in ("ready", "used")
        return s.JobView(
            id=self.id, kind=self.kind, state=state, say=say, steps=steps, started=self.started, finished=finished,
            written=self.written if ended else 0, left_out=self.left_out if ended else 0, error=error,
        )  # fmt: skip


@dataclass
class Draft:
    """What `offer` works out from a ready job: the parts, and what each brings."""

    parts: list[s.Proposed] = field(default_factory=list)
    rows: dict[str, tuple[Row, ...]] = field(default_factory=dict)
    lessons: dict[str, m.Rule] = field(default_factory=dict)
    checks: dict[str, s.Check] = field(default_factory=dict)
    waits: dict[str, s.Lesson] = field(default_factory=dict)
    unread: list[s.Unread] = field(default_factory=list)


class Project:
    def __init__(self, studio: Studio, project_id: str, new: s.NewProject) -> None:
        self.studio, self.id = studio, project_id
        self.sentence = new.sentence
        self.named = bool(new.name)
        self.name = new.name or " ".join(re.findall(r"[A-Za-z0-9']+", new.sentence)[:5]) or "Untitled eval set"
        self.files: list[s.FileView] = []
        self.imported: dict[str, tuple[Row, ...]] = {}
        """Set file id -> its usable rows."""
        self.digests: dict[str, str] = {}
        """File id -> the digest of the file as it is read now."""
        self.read_files: set[str] = set()
        """The digests of the set files whose rows a version holds."""
        self.plan: s.Plan | None = None
        self.plan_job: str | None = None
        """The plan job whose plan was taken up."""
        self.job: Job | None = None
        self.engine: Engine | None = None
        self.read_through = 0
        self.offered: tuple[s.ProposalView, Draft] | None = None
        self.came_from: dict[str, s.NoteRef] = {}
        self.stream = Stream(self)

    # ---- read

    def card(self) -> s.ProjectCard:
        engine = self.engine
        health = engine.health() if engine else None
        return s.ProjectCard(
            id=self.id, name=self.name, sentence=self.sentence, stage="open" if engine else "setup", version=engine.version if engine else 0,
            examples=health.cases_in if health else 0, trust=health.trust if health else 0.0, job=self.job.state() if self.job else None,
        )  # fmt: skip

    def all_notes(self) -> list[tuple[s.NoteRef, bool]]:
        """`sheet.notes`: every note of the log in order, each with whether it stands.

        The words of a judgement stand until a later change judges the same item again. `nth` is the place of the
        words in their change: its judgements in order, then its requests.
        """
        engine = self.engine
        if not engine:
            return []
        standing: dict[str, int] = {}
        for seq, _, change in engine.log:
            for call in change.judgements:
                standing[call.item] = seq
        titles = {key: row.title for row in engine.pool.rows for key in (row.case, row.claim)}
        found = []
        for seq, version, change in engine.log:
            said = [(call.text, call.item, standing[call.item] == seq) for call in change.judgements]
            said += [(request.text if request.kind == "note" else "", request.about, True) for request in change.requests]
            for nth, (text, item, stands) in enumerate(said):
                if text.strip():
                    found.append((s.NoteRef(seq=seq, on_version=version, text=text, item=item, nth=nth, title=titles.get(item, "") if item else ""), stands))
        return found

    def unread(self) -> tuple[tuple[s.NoteRef, bool], ...]:
        """The notes written after the newest change a version read."""
        return tuple((note, stands) for note, stands in self.all_notes() if note.seq > self.read_through)

    def brief(self) -> tuple[s.BriefLine, ...]:
        plan = self.plan
        if not plan:
            return ()
        lines = [s.BriefLine(say=f"Task: {plan.task}", source="plan")]
        lines += [s.BriefLine(say=f"{name}: {text}", source="plan") for name, text in (("Questions", plan.input_style), ("Answers", plan.answer_style), ("Keep in mind", plan.guidance)) if text]
        lines += [s.BriefLine(say=f"Tag {axis.name}: {', '.join(axis.values)}", source="plan") for axis in plan.axes]
        for rule in self.engine.active() if self.engine else ():
            lines.append(s.BriefLine(say=f"{rule_say(rule)}.", source=f"rule:{rule.id}", note=self.came_from.get(rule.id)))
        lines += [s.BriefLine(say=f"{rule_say(lesson.rule)}.", source="waiting", note=lesson.note) for lesson in plan.waiting]
        lines += [s.BriefLine(say=check.question, source=f"check:{check.name}", note=check.note) for check in plan.checks]
        lines += [s.BriefLine(say=f"Preference: {pref.say}", source=f"pref:{pref.id}") for pref in self.stream.prefs()]
        return tuple(lines)

    def view(self) -> s.StudioView:
        job = self.job
        if job and job.kind == "plan" and job.state() == "ready" and self.plan_job != job.id:
            # The plan is taken up on the first read after the job ends. The job stays `ready`: a plan is never `used`.
            self.plan_job = job.id
            self.plan = PLAN.model_copy(update={"count": self.plan.count} if self.plan else {})
            if not self.named:
                # The model names the eval set when the expert gave no name. The address stays.
                self.name = "NBA rules and the cap"
        proposal = None
        if self.offered:
            # The preview is made again on every read, so a judgement saved since shows as `stale`.
            shown = self.offered[0]
            proposal = shown.model_copy(update={"diff": self.engine.preview(shown.change)})
        notes = tuple(note for note, _ in self.unread())
        states = [one.state for one in self.stream.said.values()]
        return s.StudioView(
            project=self.card(), model=self.studio.model, files=tuple(file.model_copy(update={"used": self.engine is not None and (file.role == "material" or self.digests[file.id] in self.read_files)}) for file in self.files), plan=self.plan, job=job.view() if job else None,
            proposal=proposal, notes_unread=len(notes), notes=notes, brief=self.brief(),
            prefs=tuple(s.PrefView(id=pref.id, say=pref.say, text=self.stream.said[pref.id].say.text, told=True) for pref in self.stream.prefs()),
            working=states.count("queued") + states.count("running"), to_land=states.count("ready"), stream=self.stream.view().tag if self.engine else "",
        )  # fmt: skip

    # ---- write

    def add_file(self, upload: s.Upload) -> s.StudioView:
        if not upload.name.strip():
            raise Sorry(422, "Send a named text file.")
        if upload.role == "set":
            if Path(upload.name).suffix.lower() not in (".csv", ".json", ".jsonl"):
                raise Sorry(422, "An eval set must be a .csv, .json or .jsonl file.")
            view, rows, digest = read_set(upload)
            self.imported[view.id] = rows
        else:
            if "." in upload.name and Path(upload.name).suffix.lower() not in (".txt", ".md", ".csv", ".json", ".jsonl"):
                raise Sorry(422, "Material must be text: a .txt, .md, .csv or .json file, or pasted text.")
            digest = hashlib.sha256(upload.text.encode()).hexdigest()[:16]
            if digest in (self.digests[file.id] for file in self.files if file.role == "material"):
                return self.view()
            total = len(upload.text.encode()) + sum(file.chars for file in self.files if file.role == "material")
            if total > MATERIAL_BYTES:
                raise Sorry(422, "The material of one eval set can hold 1 MB of text in total. Send a shorter file.")
            view = s.FileView(id="m" + digest[:8], role="material", name=upload.name, chars=len(upload.text))
        self.digests[view.id] = digest
        self.files = sorted([*(file for file in self.files if file.id != view.id), view], key=lambda file: (file.role, file.name, file.id))
        return self.view()

    def remove_file(self, file_id: str) -> s.StudioView:
        """A file no example was written from is taken out of the project. The refusals are the real server's."""
        file = next((file for file in self.files if file.id == file_id), None)
        if file is None:
            raise Sorry(404, "There is no such file in this eval set.")
        job = self.job
        if job and job.state() == "running":
            raise Sorry(409, "The model is reading the files now. Stop the job or wait until it ends.")
        if self.engine is None:
            if job and job.kind != "plan" and job.state() == "ready":
                raise Sorry(409, "The first set is already written with this file. Open the set, or start a new eval set without the file.")
        elif self.offered:
            raise Sorry(409, PENDING)
        elif file.role == "material" or self.digests[file_id] in self.read_files:
            raise Sorry(409, "Examples in the set came from this file, so it stays. Leave those examples out instead.")
        self.files = [other for other in self.files if other.id != file_id]
        self.imported.pop(file_id, None)
        self.digests.pop(file_id, None)
        return self.view()

    def set_plan(self, plan: s.Plan) -> s.StudioView:
        if self.engine is None:
            if plan.checks or plan.waiting:
                raise Sorry(422, "Checks and waiting lessons come from your notes. Leave them out of a new plan.")
        else:
            if self.offered:
                raise Sorry(409, PENDING)
            old = self.plan
            now_axes = {axis.name: axis.values for axis in plan.axes}
            if any(axis.name not in now_axes or not set(axis.values) <= set(now_axes[axis.name]) for axis in old.axes):
                raise Sorry(422, "A tag or a value that examples carry cannot be removed. Leave those examples out instead.")
            if plan.checks != old.checks or not all(lesson in old.waiting for lesson in plan.waiting):
                raise Sorry(422, "Checks and waiting lessons come from your notes. You can only retire a waiting lesson here.")
        self.plan = plan
        return self.view()

    def unseen(self, n: int, taken: Collection[str] = ()) -> tuple[Row, ...]:
        """The next `n` written rows the set does not hold yet. `taken` names more rows that it once held."""
        have = {row.id for row in self.engine.pool.rows} | set(taken)
        rows: list[Row] = []
        at = 1
        while len(rows) < n:
            row = written(MORE, 1, self.plan.axes, skip=at)[0]
            at += 1
            if row.id not in have:
                rows.append(row)
        return tuple(rows)

    def waiting_files(self) -> tuple[tuple[Row, ...], tuple[str, ...]]:
        """The rows of the set files that no version holds yet, and the digests of those files."""
        have = {row.id for row in self.engine.pool.rows} if self.engine else set()
        files = [file for file in self.files if file.role == "set" and self.digests[file.id] not in self.read_files]
        rows = {row.id: row for file in files for row in self.imported[file.id] if row.id not in have}
        return tuple(rows.values()), tuple(self.digests[file.id] for file in files)

    def start(self, request: s.JobRequest) -> s.StudioView:
        old = self.job
        known = old is not None and old.id == request.id
        if request.kind != "import" and not self.studio.model.connected:
            raise Sorry(409, NO_MODEL)
        if known and old.kind != request.kind:
            raise Sorry(409, "This job id belongs to another job. Use a new id.")
        if old and old.state() == "running":
            if known:
                return self.view()
            raise Sorry(409, "The model is still working on the last request. Wait for it, or stop it.")
        if known and old.state() in ("ready", "used"):
            return self.view()
        if not known and self.offered:
            raise Sorry(409, PENDING)
        if request.count is not None and not 1 <= request.count <= 400:
            raise Sorry(422, "Ask for 1 to 400 examples.")
        plan = self.plan or s.Plan(task=self.sentence)
        rows: tuple[Row, ...] = ()
        incoming: tuple[Row, ...] = ()
        files: tuple[str, ...] = ()
        notes: tuple[tuple[s.NoteRef, bool], ...] = ()
        if request.kind == "plan":
            if self.engine:
                raise Sorry(409, "A plan is drafted before the first set exists. Change the plan on the page instead.")
            steps, seconds, done = (("Drafting a plan", 1, 0.0, 1.0),), 3.0, "The plan is ready. Change what you like, then write the examples."
        elif request.kind == "import":
            incoming, files = self.waiting_files()
            if not incoming:
                raise Sorry(409, "There is no new eval set file to read. Add a file first.")
            steps, seconds, done = (), 2.0, f"{len(incoming)} example{'' if len(incoming) == 1 else 's'} read from your file."
        elif request.kind == "generate":
            n = request.count or plan.count
            incoming, files = self.waiting_files()
            rows = self.unseen(n) if self.engine else held_out(written(BANK, n, plan.axes))
            left = sum(1 for row in rows if row.why)
            steps, seconds = (("Writing examples", n, 0.0, 0.8), ("Checking answers", n, 0.25, 1.0)), 7.0
            done = f"{len(rows) - left} examples written." + (f" {left} left out by a check." if left else "")
        else:
            notes = self.unread()
            if not notes:
                raise Sorry(409, "There is no new note to read. Leave an example out and say why, or write a note for the next version.")
            steps = (("Reading your notes", max(1, len(notes)), 0.0, 0.2), ("Rewriting examples", 1, 0.2, 0.45), ("Checking the lessons on every example", len(self.engine.pool.rows), 0.3, 0.8), ("Writing new examples", 6, 0.5, 1.0))
            seconds, done = 7.0, f"The next version is ready. {len(notes)} note{'' if len(notes) == 1 else 's'} read."
        fails = not known and request.kind == self.studio.fail_once
        if fails:
            self.studio.fail_once = None
        every = (*incoming, *rows)
        left = sum(1 for row in every if row.why)
        self.job = Job(
            id=request.id, kind=request.kind, steps=steps, seconds=seconds / self.studio.speed, started=datetime.now(timezone.utc), done=done, fails=fails,
            notes=notes, read_through=self.engine.seq if self.engine and request.kind == "revise" else self.read_through,
            rows=rows, incoming=incoming, files=files, written=len(every) - left, left_out=left,
        )  # fmt: skip
        return self.view()

    def forget(self) -> None:
        self.offered = None
        if self.engine:
            self.engine.pending = None

    def drop_proposal(self) -> None:
        """The first write of the stream discards a proposal of the earlier flow that still waits. Its notes are offers again."""
        if self.offered:
            self.forget()
            self.job.stopped, self.job.stopped_say = "cancelled", "Discarded. Nothing was changed."

    def cancel(self, job_id: str) -> s.StudioView:
        job = self.job
        if not job or job.id != job_id:
            raise Sorry(404, "Job not found.")
        if job.state() == "running":
            job.stopped = "cancelled"
        return self.view()

    # ---- proposals

    def draft(self) -> Draft:
        job, engine, plan = self.job, self.engine, self.plan
        draft = Draft()
        by_claim = {row.claim: row for row in engine.pool.rows}
        grow = None
        if job.incoming:
            many = "" if len(job.incoming) == 1 else "s"
            draft.parts.append(s.Proposed(id="import", kind="new", say=f"{len(job.incoming)} example{many} from your file.", after=tuple(row.view() for row in job.incoming)))
            draft.rows["import"] = job.incoming
        if job.kind == "generate":
            many = "" if len(job.rows) == 1 else "s"
            draft.parts.append(s.Proposed(id="write", kind="new", say=f"{len(job.rows)} new example{many}.", after=tuple(row.view() for row in job.rows)))
            draft.rows["write"] = job.rows
        for note, stands in job.notes if job.kind == "revise" else ():
            text = note.text.lower()
            held = engine.judged.get(note.item) if note.item else None
            if not stands:
                draft.unread.append(s.Unread(note=note, why=SET_ASIDE))
            elif held and held.judgement.decision == "out" and note.item in by_claim:
                old = by_claim[note.item]
                tags = dict(old.tags)
                if "easy" in text and plan.axes and plan.axes[0].name in tags:
                    # A rewrite carries the tags of the new example, which can differ from the old ones.
                    tags[plan.axes[0].name] = plan.axes[0].values[-1]
                new = replace(old, answer=FIXED.get(old.answer, f"{old.answer} Corrected after your note: {note.text}"), tags=tags, origin="rewritten", why="")
                draft.parts.append(s.Proposed(id=f"fix-{old.id}", kind="fix", say="Rewrote 1 example.", notes=(note,), before=old.view(), after=(new.view(),)))
                draft.rows[f"fix-{old.id}"] = (new,)
            elif not note.item and "season" in text and SEASON.name not in {check.name for check in plan.checks}:
                rule = make_rule({SEASON.name: SEASON.bad}, note.text)
                check = SEASON.model_copy(update={"born": engine.version + 1, "note": note})
                draft.parts.append(s.Proposed(id=f"lesson-{rule.id}", kind="lesson", say="", notes=(note,), rule=rule, check=check))
                draft.lessons[f"lesson-{rule.id}"], draft.checks[f"lesson-{rule.id}"] = rule, check
            elif not note.item and "history" in text and len(plan.axes) >= 2:
                first, second = plan.axes[0], plan.axes[1]
                rule = make_rule({first.name: first.values[-1], second.name: second.values[-1]}, note.text)
                if rule.id in {lesson.rule.id for lesson in plan.waiting}:
                    draft.parts.append(s.Proposed(id=f"lesson-{rule.id}", kind="lesson", say=f"New lesson: {rule_say(rule).lower()}.", notes=(note,), rule=rule, problem="Already a lesson."))
                else:
                    # It changes nothing now, so it is never accepted. It is kept and waits, ticked or not.
                    part = s.Proposed(id=f"lesson-{rule.id}", kind="lesson", say=f"A lesson for later: {rule_say(rule).lower()}.", notes=(note,), rule=rule, problem=WAITS)
                    draft.parts.append(part)
                    draft.waits[part.id] = s.Lesson(rule=rule, note=note, born=engine.version + 1)
            elif not note.item and "duplicate" in text and engine.rules:
                rule = next(iter(engine.rules.values()))[0]
                draft.parts.append(s.Proposed(id=f"lesson-{rule.id}", kind="lesson", say=f"New lesson: {rule_say(rule).lower()}.", notes=(note,), rule=rule, problem="Already a lesson."))
            elif not note.item and "more" in text and not grow:
                grow = note
            else:
                where = "this example is already left out as you judged" if held and held.judgement.decision == "out" else "the note does not say what to change"
                draft.unread.append(s.Unread(note=note, why=f"Nothing to do: {where}. Say what a good example looks like and the model can use it."))
        if job.kind == "revise":
            # A request for more names up to three tag terms.
            terms = " and ".join(f"{label(axis.name)} is {axis.values[1]}" for axis in plan.axes[:2])
            rows = self.unseen(6)
            draft.parts.append(s.Proposed(id="more-1", kind="new", say=f"6 new examples{f' where {terms}' if terms else ''}.", notes=(grow,) if grow else (), after=tuple(row.view() for row in rows)))
            draft.rows["more-1"] = rows
        arriving = [row for rows in draft.rows.values() for row in rows]
        for lesson in plan.waiting:
            if any(all(row.tags.get(term.facet) in term.values for term in lesson.rule.when) for row in arriving):
                part = s.Proposed(id=f"lesson-{lesson.rule.id}", kind="lesson", say=f"A lesson that was waiting now applies: {rule_say(lesson.rule).lower()}.", notes=(lesson.note,), rule=lesson.rule, locked=True)
                draft.parts.append(part)
                draft.lessons[part.id] = lesson.rule
        return draft

    def build(self, draft: Draft, accepted: tuple[str, ...]) -> tuple[Pool, tuple[m.Rule, ...]]:
        pool = self.engine.pool
        checks = (*pool.checks, *(draft.checks[part] for part in accepted if part in draft.checks))
        have = {row.id for row in pool.rows}
        rows = [*pool.rows, *(row for part in accepted for row in draft.rows.get(part, ()) if row.id not in have)]
        rows = [replace(row, checks={check.name: "yes" if row.season else "no" for check in checks}) for row in rows]
        return pool_of(tuple(rows), pool.axes, checks), tuple(draft.lessons[part] for part in accepted if part in draft.lessons)

    def installed(self, job: Job, draft: Draft | None, accepted: tuple[str, ...]) -> None:
        """What the studio keeps once a version holds the job's result."""
        if "import" in accepted or (draft is None and job.incoming):
            self.read_files |= set(job.files)
        if draft:
            # A lesson that waits is kept whether or not its box was ticked: its note counts as read.
            self.plan = self.plan.model_copy(update={"checks": self.engine.pool.checks, "waiting": (*self.plan.waiting, *draft.waits.values())})
            self.plan = self.plan.model_copy(update={"waiting": tuple(lesson for lesson in self.plan.waiting if f"lesson-{lesson.rule.id}" not in accepted)})
            for part in draft.parts:
                if part.rule and part.notes and part.id in accepted:
                    self.came_from[part.rule.id] = part.notes[0]
        self.read_through = job.read_through
        job.stopped = "used"
        self.offered = None

    def offer(self, offer: s.Offer) -> s.StudioView:
        job, engine = self.job, self.engine
        if not job or job.id != offer.job:
            raise Sorry(404, "Job not found.")
        if job.kind == "plan":
            raise Sorry(409, "A plan needs no confirmation. It is already on the page.")
        if job.state() == "used":
            return self.view()
        if job.state() != "ready":
            raise Sorry(409, "That job has no finished result to show. Wait for it, or start it again.")
        if offer.parts is not None and not offer.parts:
            # The proposal is gone for good. The same job id started again makes its draft again.
            self.forget()
            job.stopped, job.stopped_say = "cancelled", "Discarded. Nothing was changed."
            return self.view()
        if not engine:
            rows = (*job.incoming, *job.rows)
            axes = self.plan.axes if self.plan and self.plan.axes else tag_axes(rows)
            self.plan = (self.plan or s.Plan(task=self.sentence)).model_copy(update={"axes": axes})
            self.engine = Engine(self.id, pool_of(rows, axes, ()))
            self.installed(job, None, ())
            return self.view()
        draft = self.draft()
        ids = {part.id for part in draft.parts}
        if offer.parts is not None and not set(offer.parts) <= ids:
            raise Sorry(422, "Choose parts of this proposal.")
        chosen = ids if offer.parts is None else set(offer.parts)
        accepted = tuple(part.id for part in draft.parts if part.locked or (part.id in chosen and not part.problem))
        engine.pending, rules = self.build(draft, accepted)
        if engine.seq == 0:
            # Nothing is judged yet, so there is nothing to confirm: the new examples go straight in.
            engine.install()
            self.installed(job, draft, accepted)
            return self.view()
        name = hashlib.sha256(json.dumps([job.id, accepted, engine.seq]).encode()).hexdigest()[:20]
        change = m.Change(id=f"change-{name}", base=engine.seq, rebase=engine.pending.fingerprint, add_rules=rules)
        parts = tuple(part.model_copy(update={"say": self.lesson_say(part.rule)}) if not part.say else part for part in draft.parts)
        self.offered = (s.ProposalView(job=job.id, parts=parts, accepted=accepted, unread=tuple(draft.unread), change=change, diff=engine.preview(change)), draft)
        return self.view()

    def lesson_say(self, rule: m.Rule) -> str:
        engine = self.engine
        diff = engine.diff(m.Change(id="", base=engine.seq, rebase=engine.pending.fingerprint, add_rules=(rule,)))
        leaving = sum(1 for flip in engine.moved(diff) if flip.key.startswith("case:") and flip.ships == (True, False))
        against = len(diff.exceptions)
        judged = "None of your judgements disagrees." if not against else f"{against} of your judgements disagree{'s' if against == 1 else ''} and stay{'s' if against == 1 else ''} as judged."
        return f"New lesson: {rule_say(rule).lower()}. {leaving} example{'' if leaving == 1 else 's'} leave{'s' if leaving == 1 else ''}. {judged}"

    def commit(self, change: m.Change) -> m.Receipt:
        """The engine's commit, behind the studio's guard: a change that moves the set to a proposed version must be the proposal's.

        A change the log already holds passes, so a retry gets its receipt. When the commit installs the proposed
        version, the studio's own state moves with it.
        """
        engine = self.engine
        if change.rebase is not None and not (change.id in engine.changes and engine.changes[change.id][0] == change):
            if not self.offered:
                raise Sorry(409, NO_PROPOSAL)
            if self.offered[0].change != change:
                raise Sorry(409, NOT_THE_PROPOSAL)
        receipt = engine.commit(change)
        if self.offered and change.id == self.offered[0].change.id:
            proposal, draft = self.offered
            self.installed(self.job, draft, proposal.accepted)
        return receipt


def held_out(rows: list[Row]) -> tuple[Row, ...]:
    """The first set as the checks leave it: two rows out as a code check would, and one that tests a fact the set already tests."""
    out = [replace(row, why=LEFT_OUT.get(at, "")) for at, row in enumerate(rows)]
    if len(out) > SAME_FACT:
        out[SAME_FACT] = replace(out[SAME_FACT], why=f"Tests the same fact as {out[0].title}")
    return tuple(out)


def tag_axes(rows: tuple[Row, ...]) -> tuple[s.Axis, ...]:
    """The tags an imported set brings, when the plan names none."""
    values: dict[str, dict[str, None]] = {}
    for row in rows:
        for name, value in row.tags.items():
            values.setdefault(name, {})[value] = None
    return tuple(s.Axis(name=name, values=tuple(found)[: s.MAX_VALUES]) for name, found in values.items() if len(found) >= 2)[: s.MAX_AXES]


# ---------------------------------------------------------------- the stream: edits, instructions, landings

TITLE_CHARS, TEXT_CHARS, POINT_CHARS, MAX_POINTS = 120, 4000, 400, 8
CHANGED_MEANWHILE = "This example changed while you typed. Your text is still here."
MOVED = "This example was changed or judged while the model worked, so nothing was changed. Say it again."
ALL_MOVED = ("Every example this would change was changed or judged while the model worked, so nothing was changed. "
             "Say it again.")
SAME_TEXT = "Another example already has this text."
OTHER_EDIT = "This was already saved with other text, so it was not saved again. Type it again and save it."
MODEL_FAILED = "The model command stopped with an error. Nothing was changed. Send the instruction again."
GONE = "That example is not in the set any more. Open an example and send it again."
NOTHING_BACK = "Nothing of this can be taken back now. The examples it changed have changed again."
ONE_POLLS = 2
"""Reads of /api/studio that an instruction about one example runs for."""
SWEEP_POLLS = 3
"""Reads that a run through the whole set takes."""
SLOW = 6
"""How many times longer an instruction with "slow" in it runs."""
SAID_SHOWN = 30
"""How many instructions that neither wait nor work are listed."""
UNFINISHED = ("queued", "running", "ready")
NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}


def edit_problem(was: Row, title: str, question: str, answer: str, points: tuple[str, ...]) -> str | None:
    """`asks.edit_problem` and `asks.too_long`: why typed text cannot be an example, in a sentence that names the field.

    A bound on length is asked only of what the expert changed, so one field of a long example can be corrected.
    """
    if not title:
        return "Give the example a title."
    if not question:
        return "The question cannot be empty."
    if not answer and not points:
        return "Give the example an answer or a grading point."
    for name, text, before, limit in (("title", title, was.title, TITLE_CHARS), ("question", question, was.input, TEXT_CHARS), ("answer", answer, was.answer, TEXT_CHARS)):
        if text != before and len(text) > limit:
            return f"Keep the {name} under {limit} characters."
    if len(points) > max(MAX_POINTS, len(was.points)):
        return f"An example can have at most {MAX_POINTS} grading points."
    if any(len(point) > POINT_CHARS and point not in was.points for point in points):
        return f"Keep each grading point under {POINT_CHARS} characters."
    return None


def reworded(row: Row, text: str, axes: tuple[s.Axis, ...]) -> tuple[Row | None, str]:
    """What the scripted model makes of one example, and its one line. None when it changes nothing."""
    said = text.lower()
    if row.answer in FIXED and re.search(r"date|wrong|fix|correct", said):
        new, line = replace(row, answer=FIXED[row.answer]), "Corrected the answer."
    elif "short" in said:
        first = re.split(r"(?<=[.!?])\s+", row.answer)[0]
        if first == row.answer and len(row.points) < 2:
            return None, "This example is already short. Nothing was changed."
        new, line = replace(row, answer=first, points=row.points[:1]), "Cut the answer to its first sentence."
    elif "hard" in said:
        harder = {axes[0].name: axes[0].values[-1]} if axes and axes[0].name in row.tags else {}
        new = replace(
            row, input=f"{row.input} Name one case where the rule does not apply.", answer=f"{row.answer} It does not apply once a period has ended.",
            points=(*row.points, "Names one case where the rule does not apply")[:MAX_POINTS], tags={**row.tags, **harder},
        )  # fmt: skip
        line = "Asked for one case where the rule does not apply."
    else:
        new, line = replace(row, answer=f"{row.answer} This is the rule under the 2023 agreement."), "Tied the answer to the 2023 agreement."
    return replace(new, origin="rewritten", why="", named=""), line


def family_of(row_id: str) -> str:
    """The name of the family a row starts. It is not the row's id, so a page cannot take one for the other."""
    return "f-" + hashlib.sha256(row_id.encode()).hexdigest()[:8]


@dataclass
class Moved:
    """What one landing did to one family, so that Undo can take it back."""

    family: str
    old: str | None
    """The row that was live before. None for an added example."""
    new: str
    """The row that is live after. The same row as `old` when the landing left it out."""
    flipped: bool = False
    """The landing wrote "out" on the old answer, which the expert had kept."""


@dataclass
class Asked:
    """One instruction. Its state moves only when GET /api/studio is read."""

    say: s.Say
    family: str | None
    at: datetime
    state: s.SaidState = "queued"
    line: str = ""
    remember: str = ""
    polls: int = 0
    done: int = 0
    of: int = 0
    each: tuple[str, ...] = ()
    """A run through the set: the families it reads, in order."""
    saw: dict[str, str] = field(default_factory=dict)
    """The live row of each family it reads when it started. A family that moved since is skipped."""
    seen: int = 0
    """The engine's seq when it started. A family the expert judged after that is skipped."""
    adds: int = 0
    counts: dict[str, int] = field(default_factory=dict)
    ended: datetime | None = None
    """When it stopped waiting and working. A landing and an undo after that leave it as it is."""

    def end(self, state: s.SaidState, line: str = "") -> None:
        self.state, self.line = state, line
        self.ended = self.ended or now()

    @property
    def slow(self) -> int:
        return SLOW if "slow" in self.say.text.lower() else 1


class Stream:
    """The stream of one project: its families, its instructions, and what each landing did."""

    def __init__(self, project: Project) -> None:
        self.project = project
        self.families: dict[str, str] = {}
        """Family -> the id of its live row. The order is the order of the stream."""
        self.member: dict[str, str] = {}
        """Row id -> its family, for every row a family ever held."""
        self.every: dict[str, Row] = {}
        """Those rows by id. A row that left the pool is read from here when it returns."""
        self.how: dict[str, s.Changed] = {}
        """Row id -> the landing that made it the live row."""
        self.landed: dict[str, list[Moved]] = {}
        """`Changed.by` -> what that landing did."""
        self.undone: dict[str, m.Receipt | None] = {}
        self.edits: dict[str, tuple[s.Edit, m.Receipt | None]] = {}
        self.said: dict[str, Asked] = {}
        self.dismissed: set[str] = set()
        self.forgotten: set[str] = set()

    @property
    def engine(self) -> Engine:
        if self.project.engine is None:
            raise Sorry(404, "This eval set has no examples yet.")
        return self.project.engine

    # ---- read

    def sync(self) -> dict[str, Row]:
        """The rows of the pool by id. A row that no family holds starts a family of its own, at the end."""
        rows = {row.id: row for row in self.engine.pool.rows}
        for name in rows:
            if name not in self.member:
                self.member[name] = family_of(name)
                self.families[self.member[name]] = name
        self.every.update(rows)
        return rows

    def live(self, family: str | None) -> Row | None:
        return self.sync().get(self.families.get(family or "", ""))

    def unfinished(self) -> list[Asked]:
        return [one for one in self.said.values() if one.state in UNFINISHED]

    def at_work(self, one: Asked) -> tuple[str, ...]:
        """The families an instruction holds: its own, or the ones a run through the set reads now."""
        if one.say.scope == "one":
            return (one.family,)
        read = max(0, one.done - 1)
        return one.each[read : read + s.PARALLEL] if one.state == "running" else ()

    def unkept(self, by: str) -> int:
        """The kept examples a landing rewrote that still wait for a new check: the new text is live and not judged."""
        return sum(move.flipped and self.families.get(move.family) == move.new and not self.judged(self.every[move.new]) for move in self.landed.get(by, ()))

    def steady(self, one: Asked, family: str) -> bool:
        """The example is as the instruction saw it: the same row is live, and the expert has not judged it since."""
        row = self.every.get(self.families.get(family, ""))
        if row is None or row.id != one.saw.get(family):
            return False
        return not any(held.seq > one.seen for held in (self.engine.judged.get(row.claim), self.engine.judged.get(row.case)) if held)

    def can_undo(self, by: str) -> bool:
        return by not in self.undone and any(self.families.get(move.family) == move.new for move in self.landed.get(by, ()))

    def offers(self) -> tuple[s.Say, ...]:
        """`Offers` of STREAM.md: a note no instruction has run yet, as the instruction that would run it."""
        found = []
        for note, _ in self.project.unread():
            name = f"note-{note.seq}-{note.nth}"
            if name not in self.said and name not in self.dismissed:
                target = note.item.split(":", 1)[1].split("/")[0] if note.item else None
                found.append(s.Say(id=name, text=note.text[: s.SAY_CHARS], scope="one" if target else "all", target=target))
        return tuple(found)

    def prefs(self) -> tuple[s.Pref, ...]:
        """What the model remembers, oldest first: the stream lists it, and so does the Policy screen."""
        prefs = tuple(s.Pref(id=one.say.id, say=one.remember) for one in self.said.values() if one.remember and one.state in ("landed", "answered") and one.say.id not in self.forgotten)
        return prefs[-s.MAX_PREFS :]

    def view(self) -> s.StreamView:
        engine, rows = self.engine, self.sync()
        out = engine.out()
        ships = shipped(engine.pool, out)
        busy = [(one.say.id, self.at_work(one)) for one in self.unfinished()]
        found = []
        for family, name in self.families.items():
            row = rows[name]
            held = engine.judged.get(row.claim)
            by = out[row.claim].by
            if row.case in ships:
                state, why = ("kept" if held and held.judgement.decision == "in" else "check"), ""
            elif held or row.case in engine.judged:
                state, why = "out", "You left this example out."
            elif row.why:
                state, why = "out", f"A check left this out. {DETAIL[row.why]}" if row.why in DETAIL else row.why if row.why.endswith(".") else f"A check left this out. {row.why}."
            else:
                state, why = "out", f"A lesson left this out. {rule_say(engine.rules[by[5:]][0])}." if by.startswith("rule:") else "This example is not in the set."
            changed = self.how.get(name)
            found.append(s.StreamRow(
                id=name, family=family, example=row.view().model_copy(update={"tags": {**row.tags, **out[row.claim].edits}}), state=state, why=why,
                working=tuple(said for said, families in busy if family in families),
                changed=changed and changed.model_copy(update={"undo": self.can_undo(changed.by), "was_kept": changed.was_kept and not self.judged(row)}),
            ))  # fmt: skip
        shown = {row.family: row.state for row in found}
        ended = [one for one in self.said.values() if one.state not in ("queued", "running")]
        listed = [one for one in self.said.values() if one.state in ("queued", "running") or one in ended[-SAID_SHOWN:]]
        said = tuple(
            s.SaidView(
                id=one.say.id, text=one.say.text, scope=one.say.scope, target=one.say.target, count=one.say.count, family=one.family, state=one.state, say=one.line,
                done=one.done, of=one.of, undo=one.state == "landed" and self.can_undo(one.say.id), at=one.at, ended=one.ended,
                **{**one.counts, "unkept": self.unkept(one.say.id)},
                left_out=sum(move.old is None and shown.get(move.family) == "out" for move in self.landed.get(one.say.id, ())),
            )
            for one in listed
        )  # fmt: skip
        body = s.StreamView(tag="", rows=tuple(found), said=said, offers=self.offers(), prefs=self.prefs())
        return body.model_copy(update={"tag": hashlib.sha256(body.model_dump_json().encode()).hexdigest()[:12]})

    # ---- landings

    def call(self, calls: dict[str, m.Judgement], item: str, decision: m.Decision) -> None:
        held = self.engine.judged.get(item)
        if not held or held.judgement.decision != decision:
            calls[item] = m.Judgement(item=item, decision=decision, revises=held.seq if held else None)

    def judged(self, row: Row) -> bool:
        return row.claim in self.engine.judged or row.case in self.engine.judged

    def fresh(self, row: Row, family: str) -> Row:
        """`sheet.edited_id`: the row under the hash of its text, or under a hash with its title and family when a row holds that one."""
        if row.id not in self.every:
            return row
        body = json.dumps([row.input, row.answer, row.points, row.title, family])
        return replace(row, named="x-" + hashlib.sha256(body.encode()).hexdigest()[:12])

    def commit(self, by: str, rows: dict[str, Row], calls: dict[str, m.Judgement]) -> m.Receipt | None:
        """The new pool and at most one change of the landing's own. None when nothing was written to the log."""
        engine = self.engine
        engine.replaced = set(rows) - set(self.families.values())
        pool = pool_of(tuple(rows.values()), engine.pool.axes, engine.pool.checks)
        rebase = None
        if pool.fingerprint != engine.pool.fingerprint:
            engine.pending = pool
            if engine.seq == 0:
                # Nothing is judged yet, so there is nothing to carry over: the pool is installed as it is.
                engine.install()
            else:
                rebase = pool.fingerprint
        if not (rebase or calls):
            return None
        name = hashlib.sha256(json.dumps([by, engine.seq]).encode()).hexdigest()[:20]
        change = m.Change(id=f"change-{name}", base=engine.seq, rebase=rebase, judgements=tuple(calls.values()))
        # A landing is not a judgement the expert made, so the engine offers no rule for it.
        receipt = engine.commit(change).model_copy(update={"suggestions": ()})
        engine.changes[change.id] = (change, receipt)
        return receipt

    def put(self, by: str, say: str, steps: list[tuple[str, str, Row | None]], typed: bool = False) -> m.Receipt | None:
        """One landing. `steps` is (how, family, the row that becomes live). Typed text is kept. A model's text is not judged."""
        engine, rows = self.engine, self.sync()
        calls: dict[str, m.Judgement] = {}
        moved = []
        for how, family, new in steps:
            old = rows.get(self.families.get(family, ""))
            if how == "dropped":
                rows[old.id] = replace(old, why=f"Left out by your words “{say}”.")
                moved.append(Moved(family, old.id, old.id))
                continue
            kept = old is not None and engine.judged.get(old.claim)
            flipped = bool(kept and kept.judgement.decision == "in")
            if flipped:
                self.call(calls, old.claim, "out")
            if old is not None and not self.judged(old):
                del rows[old.id]
            rows.setdefault(new.id, new)
            if typed:
                self.call(calls, new.case, "in")
                self.call(calls, new.claim, "in")
            self.families[family], self.member[new.id], self.every[new.id] = new.id, family, new
            self.how[new.id] = s.Changed(by=by, how=how, say=say, before=old.view() if old else None, was_kept=flipped and not typed)
            moved.append(Moved(family, old.id if old else None, new.id, flipped))
        self.landed[by] = moved
        return self.commit(by, rows, calls)

    def edit(self, edit: s.Edit) -> s.Landing:
        if edit.by in self.edits:
            first, receipt = self.edits[edit.by]
            if first != edit:
                raise Sorry(409, OTHER_EDIT)
            return s.Landing(receipt=receipt, stream=self.view())
        rows = self.sync()
        family = self.member.get(edit.id)
        if family is None or self.families.get(family) != edit.id or edit.family not in (None, family):
            raise Sorry(409, CHANGED_MEANWHILE)
        old = rows[edit.id]
        text = (edit.title.strip(), edit.input.strip(), edit.answer.strip(), tuple(point.strip() for point in edit.points if point.strip()))
        problem = edit_problem(old, *text)
        if problem:
            raise Sorry(422, problem)
        if text == (old.title, old.input, old.answer, old.points):
            return s.Landing(stream=self.view())
        earlier = next((row for name, row in self.every.items() if self.member[name] == family and (row.title, row.input, row.answer, row.points) == text), None)
        new = replace(old, title=text[0], input=text[1], answer=text[2], points=text[3], tags={**old.tags, **engine_edits(self.engine, old)}, origin="edited", why="", named="")
        if earlier is None and any(name == new.id for other, name in self.families.items() if other != family):
            raise Sorry(409, SAME_TEXT)
        self.project.drop_proposal()
        receipt = self.put(f"edit:{edit.by}", "", [("restored" if earlier else "edited", family, earlier or self.fresh(new, family))], typed=True)
        self.edits[edit.by] = (edit, receipt)
        return s.Landing(receipt=receipt, stream=self.view())

    def undo(self, undo: s.Undo) -> s.Landing:
        if undo.id in self.undone:
            return s.Landing(receipt=self.undone[undo.id], stream=self.view())
        rows = self.sync()
        moves = self.landed.get(undo.id, [])
        back = [move for move in moves if self.families.get(move.family) == move.new]
        if not back:
            raise Sorry(409, NOTHING_BACK)
        calls: dict[str, m.Judgement] = {}
        stayed = len(moves) - len(back)
        for move in back:
            new = rows[move.new]
            if move.old == move.new:
                rows[new.id] = replace(new, why="")
            elif move.old is None and self.judged(new):
                # An added example that the expert judged since is theirs now.
                stayed += 1
            elif move.old is None:
                del rows[new.id], self.families[move.family]
            else:
                old = self.every[move.old]
                rows.setdefault(old.id, old)
                if move.flipped:
                    self.call(calls, old.claim, "in")
                if self.judged(new):
                    self.call(calls, new.claim, "out")
                else:
                    del rows[new.id]
                self.families[move.family] = old.id
        one = self.said.get(undo.id)
        if one:
            one.state = "undone"
            one.line = f"{stayed} example{' that changed since stays' if stayed == 1 else 's that changed since stay'} as {'it is' if stayed == 1 else 'they are'}." if stayed else ""
            self.forgotten.add(undo.id)
        self.undone[undo.id] = self.commit(f"undo:{undo.id}", rows, calls)
        return s.Landing(receipt=self.undone[undo.id], stream=self.view())

    # ---- instructions

    def say(self, say: s.Say) -> s.StreamView:
        if say.id in self.said or say.id in self.dismissed:
            return self.view()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", say.id):
            raise Sorry(422, "Choose an id of letters, digits, - and _.")
        if not self.project.studio.model.connected:
            raise Sorry(409, NO_MODEL)
        self.sync()
        family = self.member.get(say.target or "") if say.scope == "one" else None
        if say.scope == "one" and family not in self.families:
            raise Sorry(409, GONE)
        self.project.drop_proposal()
        self.said[say.id] = Asked(say=say, family=family, at=now())
        return self.view()

    def stop(self, name: str) -> s.StreamView:
        one = self.said.get(name)
        if one is None and name not in self.dismissed:
            if name not in {offer.id for offer in self.offers()}:
                raise Sorry(404, "There is no such instruction.")
            self.dismissed.add(name)
        elif one and one.state in ("queued", "running"):
            one.end("stopped")
            self.start()
        return self.view()

    def forget(self, name: str) -> s.StreamView:
        self.forgotten.add(name)
        return self.view()

    def start(self) -> None:
        """An instruction about one example waits for the earlier ones on it. One about the whole set waits until no other works."""
        order = list(self.said.values())
        for at, one in enumerate(order):
            if one.state != "queued":
                continue
            ahead = [other for other in order[:at] if other.state in UNFINISHED]
            if one.say.scope == "one" and any(other.family == one.family for other in ahead):
                continue
            if one.say.scope != "one" and (ahead or any(other.state in ("running", "ready") for other in order)):
                continue
            one.state, one.seen = "running", self.engine.seq
            if one.say.scope == "new":
                one.adds, one.of = one.say.count, 1 + -(-one.say.count // 8)
            elif one.say.scope == "all":
                found = re.match(r"\s*add\b\s*(\d+|one|two|three|four|five)?", one.say.text.lower())
                if found:
                    one.adds = min(5, max(1, int(NUMBERS.get(found[1], found[1] or 1))))
                else:
                    one.each, one.adds = tuple(row.family for row in self.view().rows if row.state != "out"), 1
                one.of = 2 + len(one.each)
            one.saw = {family: self.families[family] for family in (one.each if one.say.scope == "all" else (one.family,)) if family in self.families}

    def tick(self) -> None:
        """One read of /api/studio: every instruction that runs moves one step, and then the ones that wait may start."""
        for one in self.unfinished():
            if one.state != "running":
                continue
            one.polls += 1
            text = one.say.text
            if one.say.scope != "one":
                one.done = min(one.of, one.done + -(-one.of // (SWEEP_POLLS * one.slow)))
            ended = one.polls >= ONE_POLLS * one.slow if one.say.scope == "one" else one.done == one.of
            if "fail" in text.lower() and (ended or one.done * 2 >= one.of > 0):
                one.end("failed", MODEL_FAILED)
            elif not ended:
                continue
            elif one.say.scope == "new":
                # A request for new examples is carried out as it is: the model is never asked what it means.
                one.end("ready")
            elif re.search(r"\b(remember|always|never|from now on)\b", text.lower()):
                one.end("answered", "I will keep that in mind for every later instruction.")
                one.remember = text.strip()[: s.PREF_CHARS]
            elif text.strip().endswith("?"):
                one.end("answered", "It tests one rule that the plan names. Nothing was changed.")
            elif one.say.scope == "one" and self.live(one.family) is None:
                one.end("failed", GONE)
            else:
                one.end("ready", reworded(self.live(one.family), text, self.engine.pool.axes)[1] if one.say.scope == "one" else "Went through the set and wrote what you asked for.")
        self.start()

    def land(self) -> s.Landing:
        """Every ready result goes into the set, oldest first. The receipt is the newest change's."""
        self.project.drop_proposal()
        receipt = None
        for one in self.unfinished():
            if one.state == "ready":
                receipt = self.land_one(one) or receipt
        self.start()
        return s.Landing(receipt=receipt, stream=self.view())

    def land_one(self, one: Asked) -> m.Receipt | None:
        rows, text, axes = self.sync(), one.say.text, self.engine.pool.axes
        steps: list[tuple[str, str, Row | None]] = []
        if one.say.scope == "one":
            row = self.live(one.family)
            if row is None:
                one.state, one.line = "failed", GONE
                return None
            new, one.line = reworded(row, text, axes)
            if new is None:
                one.state = "answered"
                return None
            # What the expert did to the example while the model worked stays as it is.
            if self.steady(one, one.family):
                steps.append(("rewritten", one.family, self.fresh(new, one.family)))
            else:
                one.state, one.line = "failed", MOVED
                return None
        elif one.say.scope == "new":
            # A family is named by its first row. A written row that a family once held would land on that family.
            steps += [("added", family_of(row.id), row) for row in self.project.unseen(one.adds, self.member)]
        else:
            # A scope-one landing or an edit wins on its family, and so does a scope-one instruction that still works.
            held = {other.family for other in self.unfinished() if other.say.scope == "one"}
            steady = [family for family in one.each if self.steady(one, family) and family not in held]
            for at, family in enumerate(steady):
                new = reworded(rows[self.families[family]], text, axes)[0] if at % 2 == 0 else None
                if new is not None:
                    steps.append(("rewritten", family, self.fresh(new, family)))
            if re.search(r"\b(drop|remove|leave out)\b", text.lower()):
                rewritten = {family for _, family, _ in steps}
                free = [family for family in steady if family not in rewritten and not self.judged(rows[self.families[family]])]
                steps += [("dropped", family, None) for family in free[-1:]]
            steps += [("added", family_of(row.id), row) for row in self.project.unseen(one.adds, self.member)]
            one.counts["skipped"] = len(one.each) - len(steady)
            if not steps and one.each:
                one.state, one.line, one.counts["skipped"] = "failed", ALL_MOVED, 0
                return None
        one.counts.update({name: sum(1 for how, _, _ in steps if how == kind) for name, kind in (("changed", "rewritten"), ("added", "added"), ("dropped", "dropped"))})
        one.state = "landed"
        return self.put(one.say.id, text, steps)


def engine_edits(engine: Engine, row: Row) -> dict[str, str]:
    """The tag corrections in effect on a row. An edited row carries them as its own tags."""
    return engine.out()[row.claim].edits


class Studio:
    static = STATIC
    """Where the page is served from. `--static` points it at another copy."""
    lag: tuple[tuple[str, str, float], ...] = ()
    """Method, end of the path, and the seconds an answer to it waits after it is worked out."""

    def __init__(self, connected: bool = True, fail_once: str | None = None, speed: float = 1.0) -> None:
        self.model = s.ModelInfo(connected=True, label="codex_cli") if connected else s.ModelInfo(connected=False, why_not=f"{NO_MODEL} Start it with --model-cmd to connect one.")
        self.fail_once, self.speed = fail_once, speed
        self.projects: dict[str, Project] = {}

    def home(self) -> s.Home:
        return s.Home(model=self.model, projects=tuple(project.card() for project in self.projects.values()))

    def create(self, new: s.NewProject) -> Project:
        slug = "-".join(re.findall(r"[a-z0-9]+", (new.name or new.sentence).lower())[:4]) or "eval-set"
        project_id = slug if slug not in self.projects else f"{slug}-{len(self.projects) + 1}"
        self.projects[project_id] = Project(self, project_id, new)
        return self.projects[project_id]


def seeded(studio: Studio) -> None:
    ready = studio.create(s.NewProject(sentence="Questions about NBA rules and the salary cap, answered the way a league-office expert would.", name="NBA rules and the cap"))
    ready.plan = PLAN
    ready.engine = Engine(ready.id, pool_of(tuple(written(BANK, 40, AXES)), AXES, ()))
    stuck = studio.create(s.NewProject(sentence="Replies to customers who ask for a refund, judged for tone and for the right policy.", name="Refund replies"))
    stuck.plan = s.Plan(task="Write a reply to a customer who asks for a refund.", axes=(s.Axis(name="tone", values=("calm", "angry")),))
    stuck.job = Job(id="seed-job", kind="generate", steps=(("Writing examples", 40, 0.0, 0.8), ("Checking answers", 40, 0.25, 1.0)), seconds=7.0, started=datetime.now(timezone.utc), done="", stopped="interrupted")
    small = studio.create(s.NewProject(sentence="Nine questions about NBA rules and the cap, in every state the stream can show.", name="NBA small set"))
    small.plan = PLAN
    rows = written(BANK, 9, AXES)
    rows[7] = replace(rows[7], why="answer check disagreed")
    small.engine = engine = Engine(small.id, pool_of(tuple(rows), AXES, ()))
    # Two notes from before the stream: one on an answer the expert left out, one about the whole set.
    engine.commit(m.Change(id="seed-1", base=0, judgements=(m.Judgement(item=rows[6].claim, decision="out", text="This answer is out of date. Fix it with the 2023 agreement."),)))
    engine.commit(m.Change(id="seed-2", base=1, requests=(m.Request(id="seed-note", kind="note", text="Add two harder questions about trades."),)))
    engine.commit(m.Change(id="seed-3", base=2, judgements=tuple(m.Judgement(item=item, decision="in") for row in rows[:2] for item in (row.case, row.claim))))
    edited = rows[2]
    small.stream.edit(s.Edit(by="seed-edit", id=edited.id, title=edited.title, input=edited.input, answer="It resets to 14 seconds, not 24. The reset applies only when the offense keeps the ball.", points=edited.points))
    if studio.model.connected:
        # An instruction that rewrote an example the expert had kept. The example waits for a new check.
        small.stream.say(s.Say(id="seed-say", text="Make this harder", scope="one", target=rows[1].id))
        for _ in range(ONE_POLLS + 1):
            small.stream.tick()
        small.stream.land()


# ---------------------------------------------------------------- http

Answer = tuple[int, str, bytes]


def dump(value: object) -> bytes:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    elif isinstance(value, list):
        value = [entry.model_dump(mode="json") for entry in value]
    return json.dumps(value).encode()


def say(status: int, text: str) -> Answer:
    return status, JSON, dump({"say": text})


def static(name: str) -> Answer:
    path = Studio.static / name
    if "/" in name or name.startswith(".") or path.suffix not in CONTENT_TYPES or not path.is_file():
        return say(404, "No such file.")
    return 200, CONTENT_TYPES[path.suffix], path.read_bytes()


def parsed(kind: type[BaseModel], body: bytes) -> BaseModel:
    try:
        return kind.model_validate_json(body)
    except ValidationError as error:
        issue = error.errors()[0]
        raise Sorry(422, f"That is not a valid {kind.__name__}: {issue['msg']} at {'.'.join(map(str, issue['loc']))}.") from None


def engine_route(project: Project, method: str, path: str, query: dict[str, list[str]], body: bytes) -> Answer:
    engine = project.engine
    if not engine:
        return say(404, "This eval set has no examples yet.")

    def number(name: str, default: int) -> int:
        return int(query.get(name, [default])[-1])

    if method == "GET":
        if path.startswith("/api/card/"):
            key = unquote(path.removeprefix("/api/card/"))
            return (200, JSON, dump(engine.card(key))) if key in engine.pool.items else say(404, "That item is not in this set.")
        if path == "/api/diff":
            old, new = number("from", 0), number("to", engine.version)
            if old not in engine.snapshots or new not in engine.snapshots:
                return say(404, "No such version.")
            return 200, JSON, dump(engine.version_diff(old, new))
        reads = {
            "/api/state": engine.state, "/api/batch": lambda: engine.batch(number("k", 5), tuple(query.get("skip", ()))), "/api/items": lambda: engine.page(query),
            "/api/policy": engine.policy, "/api/versions": lambda: list(engine.versions), "/api/handoff": m.Handoff,
        }  # fmt: skip
        return (200, JSON, dump(reads[path]())) if path in reads else say(404, "No such route.")
    if method == "POST" and path in ("/api/preview", "/api/commit"):
        change = parsed(m.Change, body)
        if path == "/api/preview":
            return 200, JSON, dump(engine.preview(change))
        try:
            return 200, JSON, dump(project.commit(change))
        except m.Refused as refused:
            return 409, JSON, dump(refused.refusal)
    return say(404, "No such route.")


def project_route(project: Project, method: str, path: str, query: dict[str, list[str]], body: bytes) -> Answer:
    if method == "GET" and path == "/":
        return static("index.html") if project.engine else (302, f"/#p={project.id}", b"")
    stream = project.stream
    if method == "GET" and path == "/api/studio":
        if project.engine:
            stream.tick()
        return 200, JSON, dump(project.view())
    if method == "GET" and path == "/api/studio/stream":
        return 200, JSON, dump(stream.view())
    if method == "POST" and path.startswith("/api/studio/"):
        what = path.removeprefix("/api/studio/")
        if what == "edit":
            return 200, JSON, dump(stream.edit(parsed(s.Edit, body)))
        if what == "say":
            return 202, JSON, dump(stream.say(parsed(s.Say, body)))
        if what == "land":
            return 200, JSON, dump(stream.land())
        if what == "undo":
            return 200, JSON, dump(stream.undo(parsed(s.Undo, body)))
        if what.startswith("said/") and what.endswith("/stop"):
            return 200, JSON, dump(stream.stop(unquote(what[5:-5])))
        if what.startswith("prefs/") and what.endswith("/forget"):
            return 200, JSON, dump(stream.forget(unquote(what[6:-7])))
        if what == "files":
            return 200, JSON, dump(project.add_file(parsed(s.Upload, body)))
        if what == "plan":
            return 200, JSON, dump(project.set_plan(parsed(s.Plan, body)))
        if what == "jobs":
            return 202, JSON, dump(project.start(parsed(s.JobRequest, body)))
        if what == "proposal":
            return 200, JSON, dump(project.offer(parsed(s.Offer, body)))
        if what.startswith("jobs/") and what.endswith("/cancel"):
            return 200, JSON, dump(project.cancel(unquote(what[5:-7])))
        if what.startswith("files/") and what.endswith("/remove"):
            return 200, JSON, dump(project.remove_file(unquote(what[6:-7])))
        return say(404, "No such route.")
    return engine_route(project, method, path, query, body)


def route(studio: Studio, method: str, path: str, query: dict[str, list[str]], body: bytes, content_type: str) -> Answer:
    """One request in, one answer out: status, content type (the address for a 302) and the bytes."""
    if method == "POST" and not content_type.startswith(JSON):
        return say(415, "Send JSON.")
    try:
        if method == "GET" and path == "/":
            return static("studio.html")
        if method == "GET" and path.startswith("/static/"):
            return static(path.removeprefix("/static/"))
        if method == "GET" and path == "/api/home":
            return 200, JSON, dump(studio.home())
        if method == "POST" and path == "/api/projects":
            return 200, JSON, dump(studio.create(parsed(s.NewProject, body)).card())
        found = re.fullmatch(r"/p/([^/]+)(/.*)?", path)
        if found and unquote(found[1]) in studio.projects:
            if found[2] is None:
                return 302, f"{path}/", b""
            return project_route(studio.projects[unquote(found[1])], method, found[2], query, body)
        return say(404, "No such eval set." if found else "No such route.")
    except Sorry as sorry:
        return say(sorry.status, sorry.say)


def serve(port: int, studio: Studio) -> None:
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def answer(self) -> None:
            url = urlsplit(self.path)
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            with lock:
                status, content_type, payload = route(studio, self.command, url.path, parse_qs(url.query), body, self.headers.get("Content-Type", ""))
            # The answer is worked out first and held back after, so a slow answer is also an old one.
            time.sleep(max((seconds for method, end, seconds in Studio.lag if method == self.command and url.path.endswith(end)), default=0.0))
            self.send_response(status)
            self.send_header("Location" if status == 302 else "Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args: object) -> None:
            pass

        do_GET = do_POST = answer

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"mock studio on http://127.0.0.1:{port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


# ---------------------------------------------------------------- the mock's contract test


def check() -> int:
    """Drive every stream route in this process and read each answer back through its contract type.

    An answer that is not its type, a status that is not the contract's, or a script that does not do what the
    docstring says stops the run with an error. Returns the number of answers read.
    """
    read = 0

    def ask(studio: Studio, method: str, path: str, body: object = None, want: int = 200, kind: type[BaseModel] | None = None):
        nonlocal read
        url = urlsplit(f"/p/nba-small-set{path}")
        status, content_type, payload = route(studio, method, url.path, parse_qs(url.query), b"" if body is None else dump(body), JSON)
        assert status == want, f"{method} {path}: {status}, wanted {want}: {payload[:200]!r}"
        assert content_type == JSON, f"{method} {path}: {content_type}"
        read += 1
        if kind is None:
            found = json.loads(payload)
            assert set(found) == {"say"} and isinstance(found["say"], str) and found["say"], f"{method} {path}: {found}"
            return found["say"]
        return kind.model_validate_json(payload, strict=True)

    def poll(studio: Studio) -> s.StudioView:
        view = ask(studio, "GET", "/api/studio", kind=s.StudioView)
        assert view.stream == ask(studio, "GET", "/api/studio/stream", kind=s.StreamView).tag
        return view

    def states(studio: Studio, name: str, until: tuple[str, ...]) -> list[str]:
        """The states one instruction goes through, one for each read, up to the first of `until`."""
        seen = []
        while not seen or seen[-1] not in until:
            assert len(seen) < 20, seen
            poll(studio)
            seen.append(next(one.state for one in ask(studio, "GET", "/api/studio/stream", kind=s.StreamView).said if one.id == name))
        return seen

    def row_of(view: s.StreamView, family: str) -> s.StreamRow:
        return next(row for row in view.rows if row.family == family)

    studio = Studio()
    seeded(studio)
    first = ask(studio, "GET", "/api/studio/stream", kind=s.StreamView)
    assert [row.state for row in first.rows] == ["kept", "check", "kept", "check", "check", "check", "out", "out", "check"], [row.state for row in first.rows]
    assert [offer.id for offer in first.offers] == ["note-1-0", "note-2-0"] and first.offers[0].target == first.rows[6].id and first.offers[1].scope == "all"
    seed = first.rows[2].changed
    assert seed and seed.how == "edited" and seed.by == "edit:seed-edit" and seed.before and seed.undo and first.rows[2].example.answer != seed.before.answer
    # The seeded instruction rewrote a kept example: the row and the instruction both say that a keep was lost. A typed edit says neither.
    again = first.rows[1].changed
    assert again and again.how == "rewritten" and again.by == "seed-say" and again.was_kept and again.undo and not seed.was_kept
    assert [(one.id, one.state, one.changed, one.unkept, one.undo) for one in first.said] == [("seed-say", "landed", 1, 1, True)], first.said
    assert first.said[0].ended and first.said[0].ended >= first.said[0].at
    assert all(row.family != row.id and row.example.key == f"case:{row.id}" for row in first.rows)
    assert (poll(studio).working, poll(studio).to_land) == (0, 0)
    for row in first.rows:
        assert ask(studio, "GET", f"/api/card/case:{row.id}", kind=m.Card).key == f"case:{row.id}"

    # An edit lands inside its request, counts as kept, and the same `by` is the same edit.
    target = first.rows[3]
    typed = s.Edit(by="e1", id=target.id, title="Coach's challenge, what it costs", input=target.example.input, answer=target.example.answer, points=target.example.points)
    landing = ask(studio, "POST", "/api/studio/edit", typed, kind=s.Landing)
    after = row_of(landing.stream, target.family)
    assert landing.receipt and after.state == "kept" and after.id != target.id and after.example.title == typed.title
    assert after.changed and after.changed.how == "edited" and after.changed.by == "edit:e1" and after.changed.before.title == target.example.title and after.changed.undo
    assert not after.changed.was_kept
    assert ask(studio, "POST", "/api/studio/edit", typed, kind=s.Landing).receipt.seq == landing.receipt.seq
    assert ask(studio, "GET", "/api/state", kind=m.StateView).seq == landing.receipt.seq
    assert ask(studio, "POST", "/api/studio/edit", typed.model_copy(update={"by": "e2", "title": "Again"}), want=409) == CHANGED_MEANWHILE
    # The same `by` with other text is another edit, and is refused.
    assert ask(studio, "POST", "/api/studio/edit", typed.model_copy(update={"title": "Again"}), want=409) == OTHER_EDIT
    same = s.Edit(by="e3", id=after.id, family=after.family, title=after.example.title, input=after.example.input, answer=after.example.answer, points=after.example.points)
    assert ask(studio, "POST", "/api/studio/edit", same, kind=s.Landing).receipt is None
    # An edit that names a family the row is not of was typed on another example: refused as one that changed.
    assert ask(studio, "POST", "/api/studio/edit", same.model_copy(update={"by": "e3b", "family": first.rows[4].family, "title": "Typed elsewhere"}), want=409) == CHANGED_MEANWHILE
    other = first.rows[4].example
    assert ask(studio, "POST", "/api/studio/edit", same.model_copy(update={"by": "e4", "input": other.input, "answer": other.answer, "points": other.points}), want=409) == SAME_TEXT
    assert ask(studio, "POST", "/api/studio/edit", same.model_copy(update={"by": "e5", "title": "t" * 121}), want=422) == "Keep the title under 120 characters."
    assert ask(studio, "POST", "/api/studio/edit", same.model_copy(update={"by": "e6", "input": " "}), want=422) == "The question cannot be empty."
    # Typing the earlier text again brings that row back, and Undo of an edit does the same.
    back = ask(studio, "POST", "/api/studio/edit", same.model_copy(update={"by": "e7", "title": target.example.title}), kind=s.Landing)
    assert row_of(back.stream, target.family).id == target.id and row_of(back.stream, target.family).changed.how == "restored"
    undone = ask(studio, "POST", "/api/studio/undo", s.Undo(id="edit:e7"), kind=s.Landing)
    assert row_of(undone.stream, target.family).id == after.id and row_of(undone.stream, target.family).state == "kept"
    assert ask(studio, "POST", "/api/studio/undo", s.Undo(id="edit:e7"), kind=s.Landing).receipt == undone.receipt
    assert ask(studio, "POST", "/api/studio/undo", s.Undo(id="edit:nothing"), want=409) == NOTHING_BACK

    # An instruction about one example: queued, running, ready, and in the set once the page posts /land.
    one = first.rows[4]
    sent = ask(studio, "POST", "/api/studio/say", s.Say(id="a1", text="Make this harder", scope="one", target=one.id), want=202, kind=s.StreamView)
    assert sent.said[-1].state == "queued" and sent.said[-1].family == one.family and row_of(sent, one.family).working == ("a1",)
    assert sent.said[-1].ended is None
    assert ask(studio, "POST", "/api/studio/say", s.Say(id="a1", text="Make this harder", scope="one", target=one.id), want=202, kind=s.StreamView).tag == sent.tag
    assert states(studio, "a1", ("ready",)) == ["running", "running", "ready"]
    assert (poll(studio).working, poll(studio).to_land) == (0, 1)
    # `ended` is when the model's work was over. The landing leaves it as it is.
    ended = ask(studio, "GET", "/api/studio/stream", kind=s.StreamView).said[-1].ended
    landing = ask(studio, "POST", "/api/studio/land", {}, kind=s.Landing)
    assert ended and landing.stream.said[-1].ended == ended
    harder = row_of(landing.stream, one.family)
    assert landing.receipt and harder.id != one.id and harder.state == "check" and harder.working == () and harder.example.tags["difficulty"] == "hard"
    assert harder.changed.how == "rewritten" and harder.changed.by == "a1" and harder.changed.say == "Make this harder" and harder.changed.before.input == one.example.input
    assert landing.stream.said[-1].state == "landed" and landing.stream.said[-1].changed == 1 and landing.stream.said[-1].undo and landing.stream.said[-1].say
    assert landing.stream.said[-1].unkept == 0 and not harder.changed.was_kept
    assert ask(studio, "POST", "/api/studio/land", {}, kind=s.Landing).receipt is None
    assert poll(studio).to_land == 0

    # Two instructions on one example land in the order they were typed, and the second works on the first's text.
    for name in ("b1", "b2"):
        ask(studio, "POST", "/api/studio/say", s.Say(id=name, text="Tie it to the agreement", scope="one", target=harder.id), want=202, kind=s.StreamView)
    assert states(studio, "b1", ("ready",))[-1] == "ready"
    assert next(said.state for said in ask(studio, "GET", "/api/studio/stream", kind=s.StreamView).said if said.id == "b2") == "queued"
    ask(studio, "POST", "/api/studio/land", {}, kind=s.Landing)
    assert states(studio, "b2", ("ready",))[-1] == "ready"
    twice = row_of(ask(studio, "POST", "/api/studio/land", {}, kind=s.Landing).stream, one.family)
    assert twice.example.answer.count("This is the rule under the 2023 agreement.") == 2 and twice.changed.by == "b2"
    # Undo takes back the newest landing only while its row is still the live one.
    offered = {said.id: said.undo for said in ask(studio, "GET", "/api/studio/stream", kind=s.StreamView).said}
    assert offered["b2"] and not offered["b1"] and not offered["a1"], offered
    assert ask(studio, "POST", "/api/studio/undo", s.Undo(id="b1"), want=409) == NOTHING_BACK
    undone = ask(studio, "POST", "/api/studio/undo", s.Undo(id="b2"), kind=s.Landing)
    assert row_of(undone.stream, one.family).example.answer.count("2023 agreement") == 1 and undone.stream.said[-1].state == "undone" and not undone.stream.said[-1].undo

    # A kept example that a model rewrites goes back to "to check", and Undo brings the keep back.
    kept = first.rows[0]
    special = ask(studio, "GET", "/api/state", kind=m.StateView).health.special_cases
    ask(studio, "POST", "/api/studio/say", s.Say(id="k1", text="Make this harder", scope="one", target=kept.id), want=202, kind=s.StreamView)
    states(studio, "k1", ("ready",))
    landing = ask(studio, "POST", "/api/studio/land", {}, kind=s.Landing)
    assert row_of(landing.stream, kept.family).state == "check" and not landing.receipt.suggestions
    assert row_of(landing.stream, kept.family).changed.was_kept and landing.stream.said[-1].unkept == 1
    # The landing's own "out" on the text that went is not a one-off of the expert, and neither is what the undo judges.
    assert landing.receipt.health.special_cases == special, (landing.receipt.health.special_cases, special)
    undone = ask(studio, "POST", "/api/studio/undo", s.Undo(id="k1"), kind=s.Landing)
    assert row_of(undone.stream, kept.family).state == "kept" and ask(studio, "GET", "/api/state", kind=m.StateView).health.special_cases == special

    # An instruction about the whole set shows its progress, changes several examples and adds one. An example that was edited while it ran is skipped.
    before = ask(studio, "GET", "/api/studio/stream", kind=s.StreamView)
    ask(studio, "POST", "/api/studio/say", s.Say(id="s1", text="Tie every answer to the agreement", scope="all"), want=202, kind=s.StreamView)
    poll(studio)
    running = ask(studio, "GET", "/api/studio/stream", kind=s.StreamView)
    sweep = running.said[-1]
    in_set = [row for row in before.rows if row.state != "out"]
    assert (sweep.state, sweep.done, sweep.of) == ("running", 0, len(in_set) + 2) and [row.family for row in running.rows if "s1" in row.working] == [row.family for row in in_set[: s.PARALLEL]]
    mine = in_set[0]
    typed = ask(studio, "POST", "/api/studio/edit", s.Edit(by="e8", id=mine.id, title=f"{mine.example.title}, edited", input=mine.example.input, answer=mine.example.answer, points=mine.example.points), kind=s.Landing)
    assert mine.state == "kept" and row_of(typed.stream, mine.family).state == "kept" and not row_of(typed.stream, mine.family).changed.was_kept
    progress = []
    while sweep.state == "running":
        poll(studio)
        sweep = ask(studio, "GET", "/api/studio/stream", kind=s.StreamView).said[-1]
        progress.append(sweep.done)
    assert sweep.state == "ready" and progress == sorted(progress) and len(progress) == SWEEP_POLLS and progress[-1] == sweep.of, progress
    landing = ask(studio, "POST", "/api/studio/land", {}, kind=s.Landing)
    sweep = landing.stream.said[-1]
    assert (sweep.state, sweep.added, sweep.skipped) == ("landed", 1, 1) and sweep.changed >= 2 and sweep.undo, sweep
    assert len(landing.stream.rows) == len(before.rows) + 1 and landing.stream.rows[-1].changed.how == "added" and landing.stream.rows[-1].changed.before is None and landing.stream.rows[-1].state == "check"
    assert row_of(landing.stream, mine.family).changed.by == "edit:e8"
    assert sum(1 for row in landing.stream.rows if row.changed and row.changed.by == "s1") == sweep.changed + sweep.added
    undone = ask(studio, "POST", "/api/studio/undo", s.Undo(id="s1"), kind=s.Landing)
    assert len(undone.stream.rows) == len(before.rows) and not any(row.changed and row.changed.by == "s1" for row in undone.stream.rows)

    # "Add N" only adds, and "drop" leaves one unjudged example out, which is not a judgement.
    ask(studio, "POST", "/api/studio/say", s.Say(id="s2", text="Add 3 harder ones", scope="all"), want=202, kind=s.StreamView)
    states(studio, "s2", ("ready",))
    added = ask(studio, "POST", "/api/studio/land", {}, kind=s.Landing).stream
    assert (added.said[-1].added, added.said[-1].changed, len(added.rows)) == (3, 0, len(before.rows) + 3)
    # A request for new examples adds its count and moves nothing else, with words or with none. An example of it
    # that the expert leaves out is counted on its line.
    ask(studio, "POST", "/api/studio/say", s.Say(id="n1", text="", scope="new", count=2), want=202, kind=s.StreamView)
    states(studio, "n1", ("ready",))
    grown = ask(studio, "POST", "/api/studio/land", {}, kind=s.Landing).stream
    asked = grown.said[-1]
    assert (asked.scope, asked.count, asked.added, asked.changed, asked.dropped, asked.left_out, len(grown.rows)) == ("new", 2, 2, 0, 0, 0, len(added.rows) + 2), asked
    assert [row.id for row in grown.rows[: len(added.rows)]] == [row.id for row in added.rows] and all(row.changed.by == "n1" and row.changed.how == "added" for row in grown.rows[-2:])
    leave = m.Change(id="n1-out", base=ask(studio, "GET", "/api/state", kind=m.StateView).seq, judgements=(m.Judgement(item=f"case:{grown.rows[-1].id}", decision="out"),))
    ask(studio, "POST", "/api/commit", leave, kind=m.Receipt)
    assert ask(studio, "GET", "/api/studio/stream", kind=s.StreamView).said[-1].left_out == 1
    assert ask(studio, "POST", "/api/studio/say", {"id": "n2", "text": "", "scope": "new"}, want=422)
    ask(studio, "POST", "/api/studio/say", s.Say(id="s3", text="Drop the weakest one", scope="all"), want=202, kind=s.StreamView)
    states(studio, "s3", ("ready",))
    dropped = ask(studio, "POST", "/api/studio/land", {}, kind=s.Landing).stream
    gone = [row for row in dropped.rows if "Drop the weakest one" in row.why]
    assert dropped.said[-1].dropped == 1 and len(gone) == 1 and gone[0].state == "out"
    assert row_of(ask(studio, "POST", "/api/studio/undo", s.Undo(id="s3"), kind=s.Landing).stream, gone[0].family).state == "check"

    # Answered with a preference, forgotten. Answered with nothing. Failed. Stopped.
    ask(studio, "POST", "/api/studio/say", s.Say(id="p1", text="From now on, always name the season.", scope="all"), want=202, kind=s.StreamView)
    assert states(studio, "p1", ("answered",))[-1] == "answered"
    heard = ask(studio, "GET", "/api/studio/stream", kind=s.StreamView)
    assert heard.prefs == (s.Pref(id="p1", say="From now on, always name the season."),) and heard.said[-1].say
    told = poll(studio)
    assert told.prefs == (s.PrefView(id="p1", say="From now on, always name the season.", text="From now on, always name the season.", told=True),)
    assert told.brief[-1] == s.BriefLine(say="Preference: From now on, always name the season.", source="pref:p1")
    assert ask(studio, "POST", "/api/studio/prefs/p1/forget", {}, kind=s.StreamView).prefs == ()
    assert poll(studio).prefs == () and all(not line.source.startswith("pref:") for line in poll(studio).brief)
    ask(studio, "POST", "/api/studio/say", s.Say(id="q1", text="Why is this one in the set?", scope="one", target=one.id), want=202, kind=s.StreamView)
    assert states(studio, "q1", ("answered",))[-1] == "answered" and poll(studio).to_land == 0
    ask(studio, "POST", "/api/studio/say", s.Say(id="f1", text="Please fail", scope="one", target=one.id), want=202, kind=s.StreamView)
    assert states(studio, "f1", ("failed",))[-1] == "failed"
    assert ask(studio, "GET", "/api/studio/stream", kind=s.StreamView).said[-1].say == MODEL_FAILED
    ask(studio, "POST", "/api/studio/say", s.Say(id="f2", text="Fail on the whole set", scope="all"), want=202, kind=s.StreamView)
    assert states(studio, "f2", ("failed",))[-1] == "failed"
    ask(studio, "POST", "/api/studio/say", s.Say(id="x1", text="Make this harder", scope="one", target=one.id), want=202, kind=s.StreamView)
    poll(studio)
    stopped = ask(studio, "POST", "/api/studio/said/x1/stop", {}, kind=s.StreamView)
    assert stopped.said[-1].state == "stopped" and row_of(stopped, one.family).working == () and poll(studio).working == 0
    assert ask(studio, "POST", "/api/studio/said/nobody/stop", {}, want=404)

    # Offers: Run posts the offer as it is, and Dismiss is a stop on an id that never ran.
    offers = ask(studio, "GET", "/api/studio/stream", kind=s.StreamView).offers
    ran = ask(studio, "POST", "/api/studio/say", offers[0], want=202, kind=s.StreamView)
    assert [offer.id for offer in ran.offers] == ["note-2-0"] and ran.said[-1].id == "note-1-0"
    states(studio, "note-1-0", ("ready",))
    fixed = ask(studio, "POST", "/api/studio/land", {}, kind=s.Landing).stream
    assert row_of(fixed, first.rows[6].family).state == "check" and "2023-24" in row_of(fixed, first.rows[6].family).example.answer
    assert ask(studio, "POST", "/api/studio/said/note-2-0/stop", {}, kind=s.StreamView).offers == ()
    assert ask(studio, "POST", "/api/studio/say", offers[1], want=202, kind=s.StreamView).said[-1].id == "note-1-0"

    # Keep and Leave out stay plain judgements on /api/commit, and the stream follows them. The example is the one
    # the seeded instruction rewrote: once the expert has kept the new text, nothing says it waits for a check.
    last = ask(studio, "GET", "/api/studio/stream", kind=s.StreamView)
    fresh = next(row for row in last.rows if row.changed and row.changed.by == "seed-say")
    assert fresh.state == "check" and fresh.changed.was_kept and next(one.unkept for one in last.said if one.id == "seed-say") == 1
    seq = ask(studio, "GET", "/api/state", kind=m.StateView).seq
    keep = m.Change(id="c1", base=seq, judgements=tuple(m.Judgement(item=item, decision="in") for item in (f"claim:{fresh.id}/a", f"case:{fresh.id}")))
    ask(studio, "POST", "/api/commit", keep, kind=m.Receipt)
    judged = ask(studio, "GET", "/api/studio/stream", kind=s.StreamView)
    assert row_of(judged, fresh.family).state == "kept" and poll(studio).stream != last.tag
    assert not row_of(judged, fresh.family).changed.was_kept and next(one.unkept for one in judged.said if one.id == "seed-say") == 0

    # What the expert does to an example while the model works on it stays: the result changes nothing, and says so.
    # "slow" gives the time to do it.
    waits = next(row for row in judged.rows if row.state == "check")
    ask(studio, "POST", "/api/studio/say", s.Say(id="w1", text="Slowly make this harder", scope="one", target=waits.id), want=202, kind=s.StreamView)
    poll(studio)
    keep = m.Change(id="c3", base=seq + 1, judgements=tuple(m.Judgement(item=item, decision="in") for item in (f"claim:{waits.id}/a", f"case:{waits.id}")))
    ask(studio, "POST", "/api/commit", keep, kind=m.Receipt)
    assert states(studio, "w1", ("ready",)) == ["running"] * (ONE_POLLS * SLOW - 1) + ["ready"]
    skipped = ask(studio, "POST", "/api/studio/land", {}, kind=s.Landing).stream
    assert [(one.state, one.changed, one.skipped, one.say) for one in skipped.said if one.id == "w1"] == [("failed", 0, 0, MOVED)]
    assert row_of(skipped, waits.family).id == waits.id and row_of(skipped, waits.family).state == "kept"

    # An instruction that still works is listed however many ended after it. The limit cuts the others.
    ask(studio, "POST", "/api/studio/say", s.Say(id="w2", text="Slowly make this harder", scope="one", target=waits.id), want=202, kind=s.StreamView)
    poll(studio)
    for n in range(SAID_SHOWN + 1):
        ask(studio, "POST", "/api/studio/say", s.Say(id=f"z{n}", text="Make this harder", scope="one", target=fresh.id), want=202, kind=s.StreamView)
        ask(studio, "POST", "/api/studio/said/" + f"z{n}/stop", {}, kind=s.StreamView)
    many = ask(studio, "GET", "/api/studio/stream", kind=s.StreamView).said
    assert [one.id for one in many] == ["w2", *(f"z{n}" for n in range(1, SAID_SHOWN + 1))] and many[0].state == "running" and many[0].ended is None
    assert all(one.ended for one in many[1:])
    ask(studio, "POST", "/api/studio/said/w2/stop", {}, kind=s.StreamView)
    # Only a landing's own change may move the set.
    assert ask(studio, "POST", "/api/commit", m.Change(id="c2", base=seq + 2, rebase="0" * 64), want=409) == NO_PROPOSAL

    # Refusals of an instruction, and a studio with no model: the box is off, and an edit still lands.
    assert ask(studio, "POST", "/api/studio/say", s.Say(id="g1", text="Shorter", scope="one", target="x-000000000000"), want=409) == GONE
    assert ask(studio, "POST", "/api/studio/say", {"id": "g2", "text": "", "scope": "all"}, want=422)
    alone = Studio(connected=False)
    seeded(alone)
    rows = ask(alone, "GET", "/api/studio/stream", kind=s.StreamView).rows
    assert ask(alone, "POST", "/api/studio/say", s.Say(id="n1", text="Shorter", scope="all"), want=409) == NO_MODEL
    edit = s.Edit(by="n2", id=rows[3].id, title="A new title", input=rows[3].example.input, answer=rows[3].example.answer, points=rows[3].example.points)
    assert ask(alone, "POST", "/api/studio/edit", edit, kind=s.Landing).receipt
    assert not poll(alone).model.connected and poll(alone).model.why_not
    return read


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8791)
    parser.add_argument("--no-model", action="store_true", help="start with no model connected")
    parser.add_argument("--fail-once", choices=("plan", "generate", "revise", "import"), help="the first job of this kind fails half way")
    parser.add_argument("--seed", action="store_true", help="start with two projects instead of an empty home")
    parser.add_argument("--speed", type=float, default=1.0, help="how many times faster the scripted jobs run")
    parser.add_argument("--lag", action="append", default=[], metavar='"POST /api/studio/plan=2"', help="hold back answers to a method and the end of a path, in seconds")
    parser.add_argument("--static", type=Path, help="serve the page from this folder instead")
    parser.add_argument("--check", action="store_true", help="drive every stream route once, read each answer through its contract type, and exit")
    args = parser.parse_args()
    if args.check:
        print(f"mock studio: {check()} answers read through their contract types, and every scripted step did what it says")
        sys.exit(0)
    for entry in args.lag:
        found = re.fullmatch(r"(GET|POST) (\S+)=([0-9.]+)", entry)
        if not found:
            parser.error(f'--lag takes "METHOD /end/of/path=SECONDS", not {entry!r}')
        Studio.lag += ((found[1], found[2], float(found[3])),)
    if args.static:
        Studio.static = args.static.resolve()
    mock = Studio(connected=not args.no_model, fail_once=args.fail_once, speed=args.speed)
    if args.seed:
        seeded(mock)
    serve(args.port, mock)
