"""Studio tests run a real `Studio` in a temp home, with `fake_model.py` as the model command. No network, no real model."""

from __future__ import annotations

import json
import sys
import time
import uuid
from pathlib import Path

import pytest

from evalminer.studio import server
from evalminer.studio.model import Axis, JobRequest, NewProject, Offer, Plan, StudioView
from evalminer.studio.project import Project, Studio, open_studio
from evalminer.workbench.model import Change, Judgement, Receipt, Request

FAKE = f"{sys.executable} {Path(__file__).with_name('fake_model.py')}"
PLAN = Plan(
    task="Answer questions about the invented board game Tarn the way a referee would.",
    input_style="One question a player would ask.", answer_style="A short ruling and the facts it must state.",
    axes=(Axis(name="difficulty", values=("easy", "medium", "hard")),
          Axis(name="area", values=("north", "south", "east", "west"))),
    count=12,
)
"""With `plain`, slots 3, 6, 9 and 12 hold `[breaks thirds]` and slot 7 holds `[wrong]`. Slots 1, 4, 7 and 10 are easy."""


def fake(mode: str = "plain", **options: object) -> str:
    return " ".join([FAKE, "--mode", mode, *(f"--{name} {value}" for name, value in options.items())])


def fake_that_fails(folder: Path, when: str, mode: str = "plain") -> str:
    """A model command that exits 1 when the expression `when` holds for the `request`, and is the fake model otherwise."""
    script = folder / "fails_sometimes.py"
    script.write_text(f"""import json, subprocess, sys
raw = sys.stdin.read()
request = json.loads(raw)
if {when}:
    sys.stderr.write("the model is down\\n")
    sys.exit(1)
sys.stdout.write(subprocess.run({fake(mode).split()!r}, input=raw, capture_output=True, text=True, check=True).stdout)
""")
    return f"{sys.executable} {script}"


def fake_edited(folder: Path, edit: str, mode: str = "plain") -> str:
    """The fake model, with the statements `edit` run on its `reply` to the `request` before the reply is sent."""
    script = folder / "edits_the_reply.py"
    script.write_text(f"""import json, subprocess, sys
raw = sys.stdin.read()
request = json.loads(raw)
reply = json.loads(subprocess.run({fake(mode).split()!r}, input=raw, capture_output=True, text=True, check=True).stdout)
{edit}
sys.stdout.write(json.dumps(reply))
""")
    return f"{sys.executable} {script}"


def slot(row) -> int:
    """The slot the fake model wrote an example for, from an answer row or a card."""
    return int(row.heading.rsplit("-", 1)[1])


@pytest.fixture
def home(tmp_path) -> Path:
    return tmp_path / "home"


@pytest.fixture
def opening(home):
    """Open the studio on the temp home. Every studio the test opened is closed at the end."""
    opened: list[Studio] = []

    def open_it(cmd: str | None = FAKE, **options) -> Studio:
        opened.append(open_studio(home, "dana", cmd, **options))
        return opened[-1]

    yield open_it
    for studio in opened:
        studio.close()


def wait(project: Project, seconds: float = 30.0) -> StudioView:
    """The view once the newest job has stopped running."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        view = project.view()
        if view.job is None or view.job.state != "running":
            return view
        time.sleep(0.02)
    raise AssertionError("the job did not stop")


def run_job(project: Project, kind: str, id: str | None = None, count: int | None = None) -> StudioView:
    project.start(JobRequest(id=id or uuid.uuid4().hex, kind=kind, count=count))
    view = wait(project)
    assert view.job.state == "ready", view.job.say
    return view


def new_set(studio: Studio, plan: Plan = PLAN, sentence: str = "Rulings for the invented board game Tarn.") -> Project:
    """A project with its first set written by the model command and opened as version 0."""
    project = studio.project(studio.create(NewProject(sentence=sentence)).id)
    project.set_plan(plan)
    view = run_job(project, "generate", id="first")
    assert project.offer(Offer(job=view.job.id)).project.stage == "open"
    return project


def commit(project: Project, **change: object) -> Receipt:
    """Commit through the engine, as the page does. The studio itself never commits."""
    bench = project.workbench
    return bench.commit(Change(id=uuid.uuid4().hex, base=bench.seq, **change))


def judge(project: Project, key: str, decision: str, text: str = "", **more: object) -> Receipt:
    return commit(project, judgements=(Judgement(item=key, decision=decision, text=text, **more),))


def note(project: Project, text: str) -> Receipt:
    return commit(project, requests=(Request(id=uuid.uuid4().hex, kind="note", text=text),))


def answers(project: Project, **where: object) -> list:
    """The answer rows of the open set, in ledger order."""
    return list(project.workbench.browse(kind="claim", limit=1000, **where).rows)


def call(studio: Studio, method: str, path: str, body: object = None, query: dict | None = None):
    """One request through the studio's handler: (status, parsed JSON or raw bytes, headers)."""
    raw = b"" if body is None else (body.model_dump_json().encode() if hasattr(body, "model_dump_json")
                                    else json.dumps(body).encode())
    status, headers, data = server.handle(studio, method, path, query or {}, raw)
    parsed = json.loads(data) if headers.get("Content-Type", "").startswith("application/json") else data
    return status, parsed, headers


def calls(log: Path) -> list[dict]:
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
