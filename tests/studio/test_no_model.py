"""With no model command the app opens. Importing, reviewing and exporting work. The three model jobs answer 409."""

from __future__ import annotations

import json
from pathlib import Path

from evalminer.studio.model import Home, JobRequest, NewProject, Offer, StudioView, Upload
from evalminer.workbench.model import Receipt
from tests.studio.conftest import answers, call, wait

SET = (
    "question,answer,level\n"
    "How many tiles does a player draw?,Three tiles.,easy\n"
    "Who moves first?,The youngest player.,easy\n"
    "Can a tarn tile touch a ridge?,No. A tarn tile needs open ground.,hard\n"
    "What ends the game?,The last tarn tile.,hard\n"
)
NO_MODEL = {"say": "The app was started without a model command. Importing, reviewing and exporting work."}


def post(studio, path: str, body: object) -> tuple[int, dict]:
    status, answer, _ = call(studio, "POST", path, body)
    return status, answer


def test_without_a_model_command_import_review_and_export_work_and_model_jobs_answer_409(opening, home):
    studio = opening(None)
    status, body, _ = call(studio, "GET", "/api/home")
    assert status == 200
    model = Home.model_validate(body).model
    assert (model.connected, model.label, model.why_not) == (
        False, "", "Start the app with a model command to draft plans, write examples and read notes, for example: "
                   'evalminer studio --model-cmd "python -m evalminer.models.codex_cli"')
    _, card = post(studio, "/api/projects", NewProject(sentence="Rulings for the invented board game Tarn."))
    base = f"/p/{card['id']}"
    project = studio.project(card["id"])

    for kind in ("plan", "generate", "revise"):
        assert post(studio, f"{base}/api/studio/jobs", JobRequest(id=f"{kind}-1", kind=kind)) == (409, NO_MODEL)
    assert post(studio, f"{base}/api/studio/files", Upload(role="set", name="tarn.csv", text=SET))[0] == 200
    assert post(studio, f"{base}/api/studio/jobs", JobRequest(id="imp", kind="import"))[0] == 202
    assert wait(project).job.state == "ready"
    status, body = post(studio, f"{base}/api/studio/proposal", Offer(job="imp"))
    view = StudioView.model_validate(body)
    assert (status, view.project.stage, view.project.examples, view.model.connected) == (200, "open", 4, False)

    easy = [row for row in answers(project) if row.facets["level"] == "easy"]
    assert len(easy) == 2
    status, body = post(studio, f"{base}/api/commit", {"id": "c1", "base": 0, "judgements": [
        {"item": easy[0].key, "decision": "out", "text": "too easy for this set",
         "reasons": [{"facet": "level", "values": ["easy"]}]}]})
    receipt = Receipt.model_validate(body)
    assert (status, receipt.diff.cases_in) == (200, (4, 3))
    ladder = receipt.suggestions[0]
    assert ladder.say == "Leave out every answer where level is easy"
    status, body = post(studio, f"{base}/api/commit", ladder.change)
    assert (status, body["diff"]["cases_in"]) == (200, [3, 2])
    status, body = post(studio, f"{base}/api/commit", {"id": "c3", "base": 2, "requests": [
        {"id": "n1", "kind": "note", "text": "More questions about the end of the game."}]})
    assert status == 200
    view = project.view()
    assert (view.notes_unread, [line.say for line in view.brief if line.source.startswith("rule:")]) == (
        2, ["Lesson: Leave out every answer where level is easy. Because: too easy for this set"])

    assert post(studio, f"{base}/api/studio/jobs", JobRequest(id="notes", kind="revise")) == (409, NO_MODEL)
    assert post(studio, f"{base}/api/studio/jobs", JobRequest(id="more", kind="generate", count=4)) == (409, NO_MODEL)
    status, body = post(studio, f"{base}/api/commit", {"id": "c4", "base": 3, "export": True})
    files = {name: Path(path) for name, path in body["export"]["files"].items()}
    assert (status, sorted(files)) == (200, ["dataset.json", "examples.csv", "examples.jsonl"])
    assert [json.loads(line)["input"] for line in files["examples.jsonl"].read_text().splitlines()] == [
        "Can a tarn tile touch a ridge?", "What ends the game?"]
    assert [path.name for path in home.rglob("*") if "llm" in path.name] == []
    assert not (home / "cache").exists()
