"""The stream's HTTP contract (STREAM.md): an edit lands at once, is sent again safely, and is refused with a sentence."""

from __future__ import annotations

import json
import shutil
import time

import pytest

from evalminer.studio import jobs, server, sheet, store
from evalminer.studio.model import Changed, Landing, NewProject, Offer, Say, StreamRow, StreamView, StudioView, Upload
from evalminer.studio.project import Project, Studio
from evalminer.workbench.pool import load_pool
from tests.studio.conftest import answers, call, calls, fake, judge, new_set, note, run_job, slot, wait


def studio_view(studio: Studio, project: Project) -> StudioView:
    return StudioView.model_validate(call(studio, "GET", f"/p/{project.id}/api/studio")[1])


def stream(studio: Studio, project: Project) -> StreamView:
    status, body, _ = call(studio, "GET", f"/p/{project.id}/api/studio/stream")
    assert status == 200
    return StreamView.model_validate(body)


def post(studio: Studio, project: Project, path: str, body: object = None) -> tuple[int, dict]:
    """(status, body) of one write of the stream."""
    return call(studio, "POST", f"/p/{project.id}/api/studio/{path}", {} if body is None else body)[:2]


def landed(answer: tuple[int, dict]) -> Landing:
    assert answer[0] == 200, answer
    return Landing.model_validate(answer[1])


def at_slot(view: StreamView, n: int) -> StreamRow:
    """The row of the example the fake model wrote for slot `n` of the first set."""
    return next(row for row in view.rows if row.example.title.rsplit("-", 1)[-1] == str(n))


def of_family(view: StreamView, family: str) -> StreamRow:
    return next(row for row in view.rows if row.family == family)


def edit(studio: Studio, project: Project, row: StreamRow, by: str, **text: object) -> tuple[int, dict]:
    """Send the row's text back with `text` typed over it."""
    was = row.example
    return post(studio, project, "edit", {"by": by, "id": row.id, "title": was.title, "input": was.input,
                                          "answer": was.answer, "points": list(was.points), **text})


def say(studio: Studio, project: Project, id: str, text: str, target: str | None = None) -> tuple[int, dict]:
    return post(studio, project, "say", {"id": id, "text": text, "scope": "one" if target else "all", "target": target})


def settle(studio: Studio, project: Project, seconds: float = 30.0) -> StreamView:
    """Poll as the page does: land what is ready, and return the stream once no instruction waits or runs."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        view = studio_view(studio, project)
        if view.to_land:
            landed(post(studio, project, "land"))
        elif not view.working:
            return stream(studio, project)
        time.sleep(0.02)
    raise AssertionError("the instructions did not end")


def folder_of(home, project: Project):
    return home / "projects" / project.id


def records(home, project: Project) -> list[str]:
    """The `by` of every landing the project's revisions hold, oldest first."""
    folder = folder_of(home, project)
    return [one.by for n in store.revisions(folder) for one in store.read_head(folder, n).meta.landed]


def said_by_the_log(project: Project) -> list[tuple[str, str, int | None]]:
    """The judgements of the newest log entry."""
    return [(j.item, j.decision, j.revises) for j in project.workbench.history()[-1].change.judgements]


def test_an_edit_takes_the_place_of_the_example_at_once_and_counts_as_kept(opening, home):
    studio = opening()
    project = new_set(studio)
    before = stream(studio, project)
    second, fifth = at_slot(before, 2), at_slot(before, 5)
    judge(project, f"claim:{fifth.id}/a", "in")

    landing = landed(edit(studio, project, second, "e1", answer="  A typed ruling. ", points=["It states a typed fact.", " "]))

    row = of_family(landing.stream, second.family)
    entry = project.workbench.history()[-1]
    assert (row.id == second.id, row.state, row.example.answer, row.example.points, row.example.tags) == (
        False, "kept", "A typed ruling.", ("It states a typed fact.",), {"difficulty": "medium", "area": "south"})
    assert row.changed == Changed(by="edit:e1", how="edited", say="", before=second.example, undo=True)
    assert [one.family for one in landing.stream.rows] == [one.family for one in before.rows]
    assert (landing.receipt.seq, entry.change.rebase == store.read_head(folder_of(home, project), 1).fingerprint) == (2, True)
    assert said_by_the_log(project) == [(f"case:{row.id}", "in", None), (f"claim:{row.id}/a", "in", None)]
    assert call(studio, "GET", f"/p/{project.id}/api/card/case:{second.id}")[0] == 404
    answer = next(one for one in answers(project) if one.key == f"claim:{row.id}/a")
    assert (answer.facets["origin"], answer.outcome.by, answer.outcome.decision) == ("edited", "judgement", "in")
    assert (project.view().project.examples, records(home, project)) == (11, ["edit:e1"])
    assert stream(studio, project) == landing.stream
    assert (studio_view(studio, project).stream == landing.stream.tag, landing.stream.tag == before.tag) == (True, False)


def test_an_edit_on_a_set_nobody_judged_yet_sends_only_its_keep(opening, home):
    studio = opening()
    project = new_set(studio)
    seventh = at_slot(stream(studio, project), 7)

    landing = landed(edit(studio, project, seventh, "e1", title="A new title"))

    row = of_family(landing.stream, seventh.family)
    entry = project.workbench.history()[-1]
    assert (seventh.state, seventh.why) == ("out", "It holds the wrong mark.")
    assert (row.state, row.example.title, row.example.input, row.changed.how) == (
        "kept", "A new title", seventh.example.input, "edited")
    assert (landing.receipt.seq, entry.change.rebase, len(project.workbench.history())) == (1, None, 1)
    assert said_by_the_log(project) == [(f"case:{row.id}", "in", None), (f"claim:{row.id}/a", "in", None)]
    assert (project.view().project.examples, store.revisions(folder_of(home, project))) == (12, [0, 1])


def test_an_edit_of_a_kept_example_takes_the_keep_back_and_the_judged_row_stays_as_it_was(opening, home):
    studio = opening()
    project = new_set(studio)
    second = at_slot(stream(studio, project), 2)
    judge(project, f"claim:{second.id}/a", "in", edits={"area": "west"})
    kept = of_family(stream(studio, project), second.family)
    folder = folder_of(home, project)
    old_pool = load_pool(folder, store.read_head(folder, 0).fingerprint)

    landing = landed(edit(studio, project, kept, "e1", answer="A typed ruling."))

    row = of_family(landing.stream, second.family)
    new_pool = load_pool(folder, store.read_head(folder, 1).fingerprint)
    assert (kept.state, kept.example.tags["area"], row.example.tags["area"]) == ("kept", "west", "west")
    assert said_by_the_log(project) == [
        (f"claim:{second.id}/a", "out", 1), (f"case:{row.id}", "in", None), (f"claim:{row.id}/a", "in", None)]
    old_answer, new_answer = old_pool.items[f"claim:{second.id}/a"], new_pool.items[f"claim:{second.id}/a"]
    assert new_pool.items[f"case:{second.id}"] == old_pool.items[f"case:{second.id}"]
    assert (old_answer.mined, old_answer.mined_why) == ("in", "")
    assert new_answer == old_answer.model_copy(update={"mined": "out", "mined_why": "replaced"})
    assert second.id not in [one.id for one in landing.stream.rows]
    assert (row.changed.before, row.state, project.view().project.examples) == (kept.example, "kept", 11)

    back = landed(edit(studio, project, row, "e2", answer=second.example.answer))

    again = of_family(back.stream, second.family)
    assert (again.id, again.state, again.changed.how, again.changed.by, again.example.tags["area"]) == (
        second.id, "kept", "restored", "edit:e2", "west")
    assert said_by_the_log(project) == [
        (f"claim:{row.id}/a", "out", 2), (f"case:{second.id}", "in", None), (f"claim:{second.id}/a", "in", 2)]
    assert project.workbench.history()[-1].change.judgements[2].edits == {"area": "west"}
    last_pool = load_pool(folder, store.read_head(folder, 2).fingerprint)
    assert len(last_pool.items) == len(new_pool.items) == 26
    assert last_pool.items[f"claim:{second.id}/a"] == old_answer
    assert last_pool.items[f"claim:{row.id}/a"] == new_pool.items[f"claim:{row.id}/a"].model_copy(
        update={"mined": "out", "mined_why": "replaced"})


def test_an_edit_with_a_check_in_use_is_not_checked_and_still_in_the_set(opening):
    studio = opening()
    project = new_set(studio)
    note(project, "check: thirds | Does the question break the thirds rule? | yes")
    run_job(project, "revise", id="notes")
    proposal = project.offer(Offer(job="notes")).proposal
    project.workbench.commit(proposal.change)
    first = at_slot(stream(studio, project), 1)

    row = of_family(landed(edit(studio, project, first, "e1", answer="A typed ruling.")).stream, first.family)

    claim = call(studio, "GET", f"/p/{project.id}/api/card/case:{row.id}")[1]["parts"][1]
    answer = next(one for one in answers(project) if one.key == f"claim:{row.id}/a")
    assert (project.view().project.examples, [check.name for check in project.view().plan.checks]) == (7, ["thirds"])
    assert (row.state, claim["mined"], claim["outcome"]["by"]) == ("kept", {"decision": "out", "why": "not checked"}, "judgement")
    assert (claim["view"]["texts"]["left out because"], "thirds" in answer.facets) == (
        "You edited this example, so the check “thirds” has no answer yet.", False)


def test_an_edit_that_cannot_land_is_refused_with_a_sentence_and_changes_nothing(opening, home):
    studio = opening()
    project = new_set(studio)
    view = stream(studio, project)
    first, second = at_slot(view, 1), at_slot(view, 2)
    taken = {"input": second.example.input, "answer": second.example.answer, "points": list(second.example.points)}
    refusals = [
        ({"title": " "}, (422, {"say": "Give the example a title."})),
        ({"input": ""}, (422, {"say": "The question cannot be empty."})),
        ({"answer": "", "points": []}, (422, {"say": "Give the example an answer or a grading point."})),
        ({"title": "t" * 121}, (422, {"say": "Keep the title under 120 characters."})),
        ({"input": "q" * 4001}, (422, {"say": "Keep the question under 4000 characters."})),
        ({"answer": "a" * 4001}, (422, {"say": "Keep the answer under 4000 characters."})),
        ({"points": ["p"] * 9}, (422, {"say": "An example can have at most 8 grading points."})),
        ({"points": ["p" * 401]}, (422, {"say": "Keep each grading point under 400 characters."})),
        ({"by": "a/b", "answer": "x"}, (422, {"say": "Choose an id of letters, digits, - and _."})),
        ({"points": "none"}, (422, {"say": "Invalid points. Input should be a valid array"})),
        ({"id": "x-nope", "answer": "x"}, (409, {"say": "This example changed while you typed. Your text is still here."})),
        (taken, (409, {"say": "Another example already has this text."})),
    ]

    assert [edit(studio, project, first, text.pop("by", "e1"), **text) for text, _ in refusals] == [
        answer for _, answer in refusals]
    same = landed(edit(studio, project, first, "e1"))
    assert (same.receipt, same.stream, store.revisions(folder_of(home, project))) == (None, view, [0])

    moved = landed(edit(studio, project, first, "e2", answer="A typed ruling."))
    assert edit(studio, project, first, "e3", answer="Typed over the old text.") == (
        409, {"say": "This example changed while you typed. Your text is still here."})
    assert (stream(studio, project), records(home, project)) == (moved.stream, ["edit:e2"])

    again = landed(edit(studio, project, of_family(moved.stream, first.family), "e4", answer="Typed once more."))
    assert post(studio, project, "undo", {"id": "edit:e2"}) == (
        409, {"say": "Nothing of this can be taken back. Every example it changed was changed again since."})
    assert (stream(studio, project), of_family(again.stream, first.family).changed.by) == (again.stream, "edit:e4")


def test_a_limit_on_length_refuses_only_the_text_the_expert_changed(opening):
    """A file can bring text over a limit. Such an example can still be edited, one field at a time."""
    studio = opening(None)
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    points = ["p" * 401, *(f"It states fact {n}." for n in range(1, 9))]
    long = [{"title": "t" * 121, "question": f"Who moves {when}?", "answer": "a" * 4001, "points": points}
            for when in ("first", "last")]
    assert post(studio, project, "files", Upload(role="set", name="long.json", text=json.dumps(long)))[0] == 200
    assert post(studio, project, "jobs", {"id": "imp", "kind": "import"})[0] == 202
    wait(project)
    assert post(studio, project, "proposal", {"job": "imp"})[0] == 200
    first, last = stream(studio, project).rows

    def typed(row: StreamRow, by: str, **text: object) -> StreamRow:
        return of_family(landed(edit(studio, project, row, by, **text)).stream, row.family)

    titled = typed(first, "e1", title="Who starts")
    both = typed(titled, "e2", answer="The youngest player.")
    answered = typed(last, "e3", answer="The oldest player.")
    reworded = [*points[:8], "It states the last fact."]
    pointed = typed(answered, "e4", points=reworded)

    was = first.example
    assert (len(was.title), len(was.answer), len(was.points), len(was.points[0])) == (121, 4001, 9, 401)
    assert (titled.example.title, titled.example.answer) == ("Who starts", "a" * 4001)
    assert (both.example.title, both.example.answer) == ("Who starts", "The youngest player.")
    assert (answered.example.title, answered.example.answer) == ("t" * 121, "The oldest player.")
    assert pointed.example.points == tuple(reworded)
    assert [edit(studio, project, pointed, "e5", **text) for text in (
        {"title": "u" * 121}, {"answer": "b" * 4001}, {"input": "q" * 4001}, {"points": [*reworded, "One more."]},
        {"points": ["q" * 401, *reworded[1:]]})] == [
        (422, {"say": "Keep the title under 120 characters."}),
        (422, {"say": "Keep the answer under 4000 characters."}),
        (422, {"say": "Keep the question under 4000 characters."}),
        (422, {"say": "An example can have at most 8 grading points."}),
        (422, {"say": "Keep each grading point under 400 characters."})]
    assert of_family(stream(studio, project), last.family) == pointed


def test_an_edit_names_the_family_it_saw_and_is_refused_when_its_id_names_another_family_now(opening, home):
    """An example that left the set frees its id, and typed text with the same words takes it."""
    studio = opening()
    project = new_set(studio)
    view = stream(studio, project)
    second, third = at_slot(view, 2), at_slot(view, 3)
    was = second.example
    saved = {"id": second.id, "family": second.family, "title": was.title, "input": was.input, "answer": "A late ruling.",
             "points": list(was.points)}
    landed(edit(studio, project, second, "e1", answer="A typed ruling."))
    moved = landed(edit(studio, project, third, "e2", title=was.title, input=was.input, answer=was.answer,
                        points=list(was.points))).stream

    refused = post(studio, project, "edit", {**saved, "by": "e3"})
    unchanged = stream(studio, project)
    taken = landed(post(studio, project, "edit", {**saved, "by": "e4", "family": third.family})).stream
    unnamed = landed(post(studio, project, "edit", {**saved, "by": "e5", "family": None, "id": of_family(taken, third.family).id,
                                                    "answer": "A later ruling."})).stream

    assert (of_family(moved, third.family).id, of_family(moved, second.family).id == second.id) == (second.id, False)
    assert (refused, unchanged) == ((409, {"say": "This example changed while you typed. Your text is still here."}), moved)
    assert [of_family(one, third.family).example.answer for one in (taken, unnamed)] == ["A late ruling.", "A later ruling."]
    assert records(home, project) == ["edit:e1", "edit:e2", "edit:e4", "edit:e5"]


def test_the_id_of_an_edit_used_again_with_other_text_is_refused_and_with_the_same_text_answers_as_before(opening, home):
    studio = opening()
    project = new_set(studio)
    view = stream(studio, project)
    second, third = at_slot(view, 2), at_slot(view, 3)
    other = (409, {"say": "This was already saved with other text, so it was not saved again. Type it again and save it."})

    first = landed(edit(studio, project, second, "e1", answer="A typed ruling."))
    same = landed(edit(studio, project, second, "e1", answer="  A typed ruling. "))
    named = landed(post(studio, project, "edit", {
        "by": "e1", "id": second.id, "family": second.family, "title": second.example.title, "input": second.example.input,
        "answer": "A typed ruling.", "points": list(second.example.points)}))

    assert (same, named) == (first, first)
    assert edit(studio, project, second, "e1", answer="Another ruling.") == other
    assert edit(studio, project, second, "e1", answer="A typed ruling.", title="Another title") == other
    assert edit(studio, project, third, "e1", answer="A typed ruling.") == other
    assert edit(studio, project, of_family(first.stream, second.family), "e1", answer="A typed ruling.") == other
    assert post(studio, project, "edit", {
        "by": "e1", "id": second.id, "family": third.family, "title": second.example.title, "input": second.example.input,
        "answer": "A typed ruling.", "points": list(second.example.points)}) == other
    assert (stream(studio, project), records(home, project)) == (first.stream, ["edit:e1"])


def test_undo_is_offered_only_while_the_server_would_take_something_back(opening):
    """The row a rewrite removed cannot return while another example holds its id, and no Undo says it could."""
    studio = opening()
    project = new_set(studio)
    view = stream(studio, project)
    second, third = at_slot(view, 2), at_slot(view, 3)
    was = second.example
    say(studio, project, "r", "rewrite: alpha", second.id)
    offered = settle(studio, project)

    typed = landed(edit(studio, project, third, "e1", title=was.title, input=was.input, answer=was.answer,
                        points=list(was.points))).stream

    assert (offered.said[0].undo, of_family(offered, second.family).changed.undo) == (True, True)
    assert (of_family(typed, third.family).id, typed.said[0].undo, of_family(typed, second.family).changed.undo) == (
        second.id, False, False)
    nothing = (409, {"say": "Nothing of this can be taken back. Every example it changed was changed again since."})
    assert post(studio, project, "undo", {"id": "r"}) == nothing
    # The typed text counts as kept, so its row stays in the set's history with that id after the edit is undone.
    back = landed(post(studio, project, "undo", {"id": "edit:e1"})).stream
    assert (of_family(back, third.family).id, back.said[0].undo, of_family(back, second.family).changed.undo) == (
        third.id, False, False)
    assert post(studio, project, "undo", {"id": "r"}) == nothing


def test_the_stream_of_an_eval_set_with_no_examples_is_empty_and_takes_no_write(opening):
    studio = opening()
    _, card, _ = call(studio, "POST", "/api/projects", {"sentence": "Rulings for the invented board game Tarn."})
    base = f"/p/{card['id']}/api/studio"
    nothing = (409, {"say": "This eval set has no examples yet."})

    assert call(studio, "GET", f"{base}/stream")[:2] == (200, {"tag": "", "rows": [], "said": [], "offers": [], "prefs": []})
    body = {"by": "e1", "id": "x-1", "title": "T", "input": "Q?", "answer": "A."}
    assert call(studio, "POST", f"{base}/edit", body)[:2] == nothing
    assert call(studio, "POST", f"{base}/say", {"id": "s1", "text": "more", "scope": "all"})[:2] == nothing
    assert call(studio, "POST", f"{base}/land", {})[:2] == nothing
    assert call(studio, "POST", f"{base}/undo", {"id": "s1"})[:2] == nothing
    assert call(studio, "POST", f"{base}/said/s1/stop")[:2] == (404, {"say": "This eval set has no examples yet."})
    assert call(studio, "POST", f"{base}/prefs/s1/forget")[:2] == (404, {"say": "There is no such instruction."})
    view = StudioView.model_validate(call(studio, "GET", base)[1])
    assert (view.working, view.to_land, view.stream) == (0, 0, "")


def test_a_landing_that_would_lose_a_judged_item_is_refused_and_leaves_nothing_behind(opening, home, monkeypatch):
    """Invariant C's last guard: whatever the landing function hands over, a judged item cannot leave or change."""
    studio = opening()
    project = new_set(studio)
    view = stream(studio, project)
    second, fifth = at_slot(view, 2), at_slot(view, 5)
    judge(project, f"claim:{fifth.id}/a", "in")
    kept = stream(studio, project)
    land = sheet.land

    def loses_a_judged_row(rows, *rest, **more):
        rows, history, landed = land(rows, *rest, **more)
        return tuple(row for row in rows if row.id != fifth.id), history, landed

    monkeypatch.setattr(sheet, "land", loses_a_judged_row)

    assert edit(studio, project, second, "e1", answer="A typed ruling.") == (
        409, {"say": "This would change 1 example you judged, so nothing was changed. Try again."})
    assert (stream(studio, project), project.workbench.seq) == (kept, 1)
    assert sorted(path.name for path in (folder_of(home, project) / "studio" / "rev").iterdir()) == ["0000"]


class Crash(BaseException):
    """Stands for the process dying: no handler of the studio catches it by name."""


@pytest.mark.parametrize("judged_first", [False, True])
@pytest.mark.parametrize("at", ["before publish", "after publish", "after install", "after commit"])
def test_an_edit_sent_again_after_a_crash_lands_once(opening, home, monkeypatch, at, judged_first):
    """Invariant I for `Edit.by`, with a crash between each pair of steps of a landing."""
    studio = opening()
    project = new_set(studio)
    view = stream(studio, project)
    second = at_slot(view, 2)
    if judged_first:
        judge(project, f"claim:{at_slot(view, 5).id}/a", "in")
    seq = 2 if judged_first else 1
    publish, installed, commit = store.Scratch.publish, Project._installed, server._commit

    def publish_dies(self, *args, **more):
        # A process that dies leaves its scratch folder behind, and no handler removes it.
        shutil.copytree(self.folder, self.folder.with_name("writing-left"))
        raise Crash

    def install_dies(self, n):
        raise Crash

    def commit_dies(project, change):
        if at == "after commit":
            commit(project, change)
        raise Crash

    with monkeypatch.context() as patch:
        if at == "before publish":
            patch.setattr(store.Scratch, "publish", publish_dies)
        if at == "after publish":
            patch.setattr(Project, "_installed", install_dies)
        if at in ("after install", "after commit"):
            patch.setattr(server, "_commit", commit_dies)
        with pytest.raises(Crash):
            edit(studio, project, second, "e1", answer="A typed ruling.")
    studio.close()
    studio = opening()
    project = studio.project(project.id)

    first = landed(edit(studio, project, second, "e1", answer="A typed ruling."))
    again = landed(edit(studio, project, second, "e1", answer="A typed ruling."))

    row = of_family(first.stream, second.family)
    assert (row.state, row.example.answer, row.changed.by) == ("kept", "A typed ruling.", "edit:e1")
    assert (first.receipt.seq, again.receipt, again.stream) == (seq, first.receipt, first.stream)
    assert (store.revisions(folder_of(home, project)), records(home, project)) == ([0, 1], ["edit:e1"])
    assert [entry.seq for entry in project.workbench.history() if any(
        j.item == f"claim:{row.id}/a" for j in entry.change.judgements)] == [seq]
    assert (project.workbench.seq, studio_view(studio, project).to_land) == (seq, 0)
    assert sorted(path.name for path in (folder_of(home, project) / "studio" / "rev").iterdir()) == ["0000", "0001"]


def test_a_note_from_before_the_stream_is_offered_until_it_runs_once_or_is_dismissed(opening, home, tmp_path):
    log = tmp_path / "calls.jsonl"
    studio = opening(fake(log=log))
    project = new_set(studio)
    second = at_slot(stream(studio, project), 2)
    judge(project, f"claim:{second.id}/a", "out", "append: tighter")
    note(project, "what is missing here?")

    offers = stream(studio, project).offers
    ran = post(studio, project, "say", offers[0].model_dump(mode="json"))
    dismissed = StreamView.model_validate(post(studio, project, "said/note-2-0/stop")[1])
    after = settle(studio, project)
    post(studio, project, "say", offers[0].model_dump(mode="json"))
    studio.close()
    studio = opening(fake(log=log))
    project = studio.project(project.id)

    assert offers == (Say(id="note-1-0", text="append: tighter", scope="one", target=second.id),
                      Say(id="note-2-0", text="what is missing here?", scope="all"))
    assert (ran[0], dismissed.offers, after.offers, stream(studio, project)) == (202, (), (), after)
    row = of_family(after, second.family)
    assert ([(one.id, one.state) for one in after.said], row.example.answer, row.state) == (
        [("note-1-0", "landed")], f"{second.example.answer} tighter", "check")
    assert post(studio, project, "say", offers[1].model_dump(mode="json")) == (
        409, {"say": "You dismissed this note. Type it into the box to run it."})
    assert post(studio, project, "said/note-2-0/stop")[0] == 200
    assert [c["purpose"] for c in calls(log) if c["event"] == "start" and c["purpose"].startswith("studio.") and c["purpose"] in (
        "studio.instruct", "studio.route")] == ["studio.instruct"]
    assert (studio_view(studio, project).notes_unread, records(home, project)) == (2, ["note-1-0"])


def test_a_note_on_a_kept_example_is_still_offered_after_a_landing_took_the_keep_back(opening, home):
    """A landing's own "out" on the old text is not the expert judging again, so the expert's words stand."""
    studio = opening()
    project = new_set(studio)
    view = stream(studio, project)
    second, fifth = at_slot(view, 2), at_slot(view, 5)
    judge(project, f"claim:{second.id}/a", "in", "append: more nuance")
    judge(project, f"claim:{fifth.id}/a", "in", "append: an example")
    judge(project, f"claim:{fifth.id}/a", "in", revises=2)
    offer = Say(id="note-1-0", text="append: more nuance", scope="one", target=second.id)
    before = stream(studio, project).offers

    say(studio, project, "all", "every ; append: checked")
    after = settle(studio, project)
    taken_back = said_by_the_log(project)
    new = of_family(after, second.family)
    typed = landed(edit(studio, project, new, "e1", title="A typed title")).stream
    undone = landed(post(studio, project, "undo", {"id": "edit:e1"})).stream
    ran = post(studio, project, "say", undone.offers[0].model_dump(mode="json"))
    done = settle(studio, project)

    # The expert judged the fifth example again, so the words of its first keep were set aside.
    assert before == (offer,)
    assert taken_back == [(f"claim:{second.id}/a", "out", 1), (f"claim:{fifth.id}/a", "out", 3)]
    assert (new.id == second.id, new.example.answer) == (False, f"{second.example.answer} checked")
    assert after.offers == (offer.model_copy(update={"target": new.id}),)
    assert typed.offers == (offer.model_copy(update={"target": of_family(typed, second.family).id}),)
    assert (undone.offers, ran[0], done.offers) == (after.offers, 202, ())
    assert ([(one.id, one.state) for one in done.said], of_family(done, second.family).example.answer) == (
        [("all", "landed"), ("note-1-0", "landed")], f"{second.example.answer} checked more nuance")


@pytest.mark.parametrize("write", ["edit", "say", "land"])
def test_the_first_write_of_the_stream_discards_a_proposal_that_still_waits(opening, home, write):
    studio = opening()
    project = new_set(studio)
    second = at_slot(stream(studio, project), 2)
    note(project, "lesson: difficulty=easy")
    run_job(project, "revise", id="notes")
    waiting = project.offer(Offer(job="notes")).proposal
    folder = folder_of(home, project)
    offer = Say(id="note-1-0", text="lesson: difficulty=easy", scope="all")
    assert (waiting.job, store.revisions(folder), stream(studio, project).offers) == ("notes", [0, 1], (offer,))

    if write == "edit":
        assert landed(edit(studio, project, second, "e1", answer="A typed ruling.")).receipt.seq == 2
    if write == "say":
        assert say(studio, project, "s1", "why is this one hard?", second.id)[0] == 202
    if write == "land":
        assert landed(post(studio, project, "land")).receipt is None

    view = studio_view(studio, project)
    assert (view.proposal, view.job.state, view.job.say, view.notes_unread) == (
        None, "cancelled", "Discarded. Nothing was changed.", 1)
    assert (store.revisions(folder), records(home, project)) == (([0, 1], ["edit:e1"]) if write == "edit" else ([0], []))
    assert (stream(studio, project).offers, list(project.workbench.policy().rules)) == ((offer,), [])
    assert call(studio, "POST", f"/p/{project.id}/api/commit", waiting.change)[:2] == (
        409, {"say": "There is no proposed version to apply."})


BEFORE_THE_STREAM = {
    store.Meta: {"landed", "history"},
    jobs.Given: {"prefs", "instruction", "states", "taken", "seen"},
    sheet.Draft: {"remember", "dropped", "every", "saw"},
}
"""The stored fields the stream added. A file written before it holds none of them."""


def test_an_eval_set_stored_before_the_stream_opens_as_it_is_and_takes_every_stream_write(opening, home, monkeypatch):
    with monkeypatch.context() as patch:
        for model, fields in BEFORE_THE_STREAM.items():
            patch.setattr(model, "model_dump_json", lambda self, _dump=model.model_dump_json, _fields=fields, **how: _dump(
                self, exclude=_fields, **how))
        first = opening()
        project = new_set(first)
        easy = next(row for row in answers(project) if slot(row) == 1)
        judge(project, easy.key, "in", edits={"area": "west"})
        note(project, "lesson: difficulty=hard")
        run_job(project, "revise", id="notes")
        proposal = project.offer(Offer(job="notes")).proposal
        project.workbench.commit(proposal.change)
        note(project, "what is missing here?")
        first.close()
    folder = folder_of(home, project)
    stored = [json.loads(path.read_text()) for name in ("episodes.json", "job.json", "draft.json") for path in folder.rglob(name)]
    assert (len(stored), [key for one in stored for key in one if key in set().union(*BEFORE_THE_STREAM.values())]) == (7, [])

    studio = opening()
    project = studio.project(project.id)
    view = stream(studio, project)
    one, two = at_slot(view, 1), at_slot(view, 2)

    assert (len(view.rows), view.said, view.prefs, view.offers) == (
        12, (), (), (Say(id="note-4-0", text="what is missing here?", scope="all"),))
    assert [(row.state, row.changed) for row in view.rows] == [
        ("kept", None), ("check", None), ("out", None), ("check", None), ("check", None), ("out", None), ("out", None),
        ("check", None), ("out", None), ("check", None), ("check", None), ("out", None)]
    assert (one.example.tags["area"], project.view().project.version, project.view().project.examples) == ("west", 2, 7)

    typed = landed(edit(studio, project, one, "e1", answer="A typed ruling."))
    assert say(studio, project, "s1", "rewrite: shorter", two.id)[0] == 202
    said = settle(studio, project)
    back = landed(post(studio, project, "undo", {"id": "s1"}))
    again = landed(post(studio, project, "undo", {"id": "edit:e1"}))

    assert (typed.receipt.seq, of_family(typed.stream, one.family).state, of_family(said, two.family).example.answer) == (
        5, "kept", "Said: shorter")
    assert [(row.id, row.state, row.example) for row in again.stream.rows] == [
        (row.id, row.state, row.example) for row in view.rows]
    assert (back.receipt.seq, again.receipt.seq, records(home, project), store.revisions(folder)) == (
        7, 8, ["edit:e1", "s1", "undo:s1", "undo:edit:e1"], [0, 1, 2, 3, 4, 5])
    assert (project.view().project.version, project.view().project.examples) == (6, 7)
