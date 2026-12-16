"""An uploaded file can be taken back until examples were written from it."""

from __future__ import annotations

import hashlib
import json

from evalminer.studio import store
from evalminer.studio.model import JobRequest, NewProject, Offer, StudioView, Upload
from tests.studio.conftest import PLAN, call, fake, new_set, wait

A = "question,answer\nWho moves first?,The youngest player.\nHow many tiles?,Three tiles.\n"
B = "question,answer\nCan a tarn touch a ridge?,No.\n"
CHANGED = (409, {"say": "A file this result was made from was removed or changed. Start a new job."})
BUSY = (409, {"say": "The model is still working on the last request. Wait for it, or stop it."})


def names(body: dict) -> list[str]:
    return [file.name for file in StudioView.model_validate(body).files]


def add(studio, project, **fields: object) -> dict:
    status, body, _ = call(studio, "POST", f"/p/{project.id}/api/studio/files", Upload(**fields))
    assert status == 200
    return body


def remove(studio, project, file_id: str):
    status, body, _ = call(studio, "POST", f"/p/{project.id}/api/studio/files/{file_id}/remove")
    return status, body


def test_a_file_chosen_by_mistake_is_removed_before_the_first_set_and_only_the_other_is_imported(opening):
    studio = opening(None)
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    add(studio, project, role="set", name="a.csv", text=A)
    body = add(studio, project, role="set", name="b.csv", text=B)
    assert names(body) == ["a.csv", "b.csv"]
    wrong = next(file.id for file in StudioView.model_validate(body).files if file.name == "a.csv")

    status, body = remove(studio, project, wrong)

    assert (status, names(body)) == (200, ["b.csv"])
    project.start(JobRequest(id="imp", kind="import"))
    assert wait(project).job.written == 1
    assert remove(studio, project, wrong) == (404, {"say": "There is no such file in this eval set."})


def test_material_and_a_file_the_set_was_made_from_stay_once_the_set_is_open(opening):
    studio = opening()
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    used = StudioView.model_validate(add(studio, project, role="set", name="a.csv", text=A)).files[0].id
    project.set_plan(PLAN)
    project.start(JobRequest(id="first", kind="generate"))
    assert wait(project).job.state == "ready"
    assert project.offer(Offer(job="first")).project.stage == "open"
    stays = {"say": "Examples in the set came from this file, so it stays. Leave those examples out instead."}

    assert remove(studio, project, used) == (409, stays)
    assert [(file.name, file.used) for file in project.view().files] == [("a.csv", True)]

    body = add(studio, project, role="material", name="more.md", text="A ridge blocks a tarn.")
    late = next(file.id for file in StudioView.model_validate(body).files if file.name == "more.md")
    assert remove(studio, project, late) == (409, stays)

    body = add(studio, project, role="set", name="b.csv", text=B)
    pending = next(file.id for file in StudioView.model_validate(body).files if file.name == "b.csv")
    status, body = remove(studio, project, pending)
    assert (status, names(body)) == (200, ["more.md", "a.csv"])
    assert [(file.name, file.used) for file in StudioView.model_validate(add(studio, project, role="set", name="b.csv", text=B)).files] == [
        ("more.md", True), ("a.csv", True), ("b.csv", False)]


def test_a_file_stays_while_the_first_set_written_with_it_waits_to_be_opened(opening):
    studio = opening()
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    body = add(studio, project, role="set", name="a.csv", text=A)
    file = StudioView.model_validate(body).files[0].id
    project.set_plan(PLAN)
    project.start(JobRequest(id="first", kind="generate"))
    assert wait(project).job.state == "ready"

    assert remove(studio, project, file) == (409, {
        "say": "The first set is already written with this file. Open the set, or start a new eval set without the file."})
    assert names(call(studio, "GET", f"/p/{project.id}/api/studio")[1]) == ["a.csv"]


def test_a_file_stays_while_a_draft_made_with_it_waits_to_be_shown(opening):
    studio = opening()
    project = new_set(studio)
    file = StudioView.model_validate(add(studio, project, role="set", name="b.csv", text=B)).files[0].id
    project.start(JobRequest(id="imp", kind="import"))
    assert wait(project).job.state == "ready"

    assert remove(studio, project, file) == (409, {
        "say": "A draft made with the files as they were waits for you. Show the proposal, then apply it or discard it first."})
    assert [f.name for f in project.view().files] == ["b.csv"]


def test_a_file_that_gave_no_example_can_be_removed_after_an_import(opening):
    studio = opening()
    project = new_set(studio)
    add(studio, project, role="set", name="b.csv", text=B)
    body = add(studio, project, role="set", name="blank.csv", text="question,answer\n,An answer with no question.\n")
    blank = next(f.id for f in StudioView.model_validate(body).files if f.name == "blank.csv")
    project.start(JobRequest(id="imp", kind="import"))
    assert wait(project).job.state == "ready"
    project.offer(Offer(job="imp"))
    assert [(f.name, f.used) for f in project.view().files] == [("b.csv", True), ("blank.csv", False)]

    status, body = remove(studio, project, blank)

    assert (status, names(body)) == (200, ["b.csv"])


def test_a_result_made_from_a_file_that_was_removed_since_cannot_be_applied(opening):
    studio = opening(fake(sleep=300))
    project = new_set(studio)
    before = project.view().project
    file = StudioView.model_validate(add(studio, project, role="set", name="b.csv", text=B)).files[0].id
    project.start(JobRequest(id="imp", kind="import"))
    assert wait(project).job.state == "ready"
    project.start(JobRequest(id="more", kind="generate"))
    project.cancel("more")
    assert (project.view().job.id, remove(studio, project, file)[0]) == ("more", 200)

    assert call(studio, "POST", f"/p/{project.id}/api/studio/proposal", Offer(job="imp"))[:2] == CHANGED
    add(studio, project, role="set", name="b.csv", text=A)
    assert call(studio, "POST", f"/p/{project.id}/api/studio/proposal", Offer(job="imp"))[:2] == CHANGED

    after = project.view()
    assert (after.proposal, after.project.examples, after.project.version) == (None, before.examples, before.version)

    status, body, _ = call(studio, "POST", f"/p/{project.id}/api/studio/proposal", Offer(job="imp", parts=()))

    assert (status, project._jobs.view("imp").say) == (200, "Discarded. Nothing was changed.")


def removed_behind_a_stopped_job(studio, project, file_id: str, kind: str = "generate") -> None:
    """Remove a file while a finished result waits: a newer job that was stopped is the newest one, so the file can go.

    The newer job must ask the model something new. A job whose replies are all cached can end before the stop.
    """
    project.start(JobRequest(id="more", kind=kind))
    project.cancel("more")
    assert (project.view().job.id, remove(studio, project, file_id)[0]) == ("more", 200)


def test_a_result_that_cites_material_that_was_removed_since_cannot_be_applied(opening):
    studio = opening(fake(sleep=300))
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    rules = StudioView.model_validate(
        add(studio, project, role="material", name="rules.txt", text="A tarn tile needs open ground.")).files[0].id
    project.set_plan(PLAN.model_copy(update={"count": 2}))
    project.start(JobRequest(id="first", kind="generate"))
    assert wait(project).job.state == "ready"
    removed_behind_a_stopped_job(studio, project, rules, kind="plan")

    assert call(studio, "POST", f"/p/{project.id}/api/studio/proposal", Offer(job="first"))[:2] == CHANGED
    assert project.view().project.stage == "setup"


def test_material_with_the_bytes_of_a_removed_set_file_does_not_stand_in_for_it(opening):
    studio = opening(fake(sleep=300))
    project = new_set(studio)
    file = StudioView.model_validate(add(studio, project, role="set", name="b.csv", text=B)).files[0].id
    project.start(JobRequest(id="imp", kind="import"))
    assert wait(project).job.state == "ready"
    removed_behind_a_stopped_job(studio, project, file)
    tags = tuple(axis.name for axis in project.view().plan.axes)
    roles = store.parse_set(Upload(role="set", name="b.csv", text=B), tags)[2]
    same_digest = json.dumps([B, sorted(roles.items())])
    assert hashlib.sha256(same_digest.encode()).hexdigest()[:16] in project._jobs.given("imp").set_files

    add(studio, project, role="material", name="copy.txt", text=same_digest)

    assert call(studio, "POST", f"/p/{project.id}/api/studio/proposal", Offer(job="imp"))[:2] == CHANGED


def test_a_result_is_applied_after_material_it_does_not_cite_was_removed(opening):
    studio = opening(fake(sleep=300))
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    add(studio, project, role="set", name="a.csv", text=A)
    rules = next(file.id for file in StudioView.model_validate(
        add(studio, project, role="material", name="rules.txt", text="A tarn tile needs open ground.")).files
        if file.role == "material")
    project.start(JobRequest(id="imp", kind="import"))
    assert wait(project).job.state == "ready"
    removed_behind_a_stopped_job(studio, project, rules, kind="plan")

    status, body, _ = call(studio, "POST", f"/p/{project.id}/api/studio/proposal", Offer(job="imp"))

    opened = StudioView.model_validate(body).project
    assert (status, opened.stage, opened.examples, names(body)) == (200, "open", 2, ["a.csv"])


def test_the_first_set_is_not_opened_while_a_plan_job_runs(opening):
    studio = opening(fake(sleep=300))
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    add(studio, project, role="set", name="a.csv", text=A)
    project.start(JobRequest(id="imp", kind="import"))
    assert wait(project).job.state == "ready"
    project.start(JobRequest(id="plan", kind="plan"))

    assert call(studio, "POST", f"/p/{project.id}/api/studio/proposal", Offer(job="imp"))[:2] == BUSY
    after = wait(project)
    assert (after.project.stage, after.job.state, [axis.name for axis in after.plan.axes]) == (
        "setup", "ready", ["difficulty", "area"])
