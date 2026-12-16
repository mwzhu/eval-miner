"""A landing between its install and its commit (STREAM.md, invariants G and I): what a crash or an answer nobody can
read leaves behind is finished before anything else, and never deleted while the log holds it."""

from __future__ import annotations

from pathlib import Path

import pytest

from evalminer.studio import server, store
from evalminer.studio.model import Offer
from evalminer.workbench import session
from tests.studio.conftest import call, new_set, note, run_job
from tests.studio.test_stream import (Crash, at_slot, edit, folder_of, landed, of_family, post, records, said_by_the_log,
                                      stream, studio_view)
from tests.studio.test_stream_kept import keep

UNSURE = (500, {"say": "The app could not confirm that this change was saved. Reload the page. If the change is not "
                       "there, make it again."})
UNCLEAR = (500, b'{"say": "The change may or may not have been saved: disk. Stop the workbench and start it again to see which."}')
"""What the engine's commit route answers when it could neither sync the log line nor cut it back."""


def a_judged_set(opening, judged_first: bool):
    """A set with or without a first judgement, the example an edit will change, another one, and the seq of the log."""
    studio = opening()
    project = new_set(studio)
    view = stream(studio, project)
    if judged_first:
        keep(studio, project, at_slot(view, 5))
    return studio, project, at_slot(view, 2), at_slot(view, 8), 1 if judged_first else 0


def cut_short(opening, studio, project, row, monkeypatch):
    """Send an edit of `row` and die between the install of its revision and its commit. The studio opened again."""
    def dies(project, change):
        raise Crash

    with monkeypatch.context() as patch:
        patch.setattr(server, "_commit", dies)
        with pytest.raises(Crash):
            edit(studio, project, row, "e1", answer="A typed ruling.")
    studio.close()
    studio = opening()
    return studio, studio.project(project.id)


@pytest.mark.parametrize("judged_first", [False, True])
def test_a_landing_a_crash_cut_short_is_finished_before_another_change_is_taken(opening, home, monkeypatch, judged_first):
    studio, project, second, eighth, seq = a_judged_set(opening, judged_first)
    studio, project = cut_short(opening, studio, project, second, monkeypatch)
    commit = f"/p/{project.id}/api/commit"
    other = {"id": "other", "base": seq, "judgements": [{"item": f"claim:{eighth.id}/a", "decision": "out", "text": "dull"}]}

    waits = studio_view(studio, project).to_land
    refused = call(studio, "POST", commit, other)
    row = of_family(stream(studio, project), second.family)

    assert waits == 1
    assert (refused[0], refused[1]["reason"], refused[1]["say"]) == (
        409, "stale", "Refresh the workbench and review this change again.")
    assert (row.state, row.example.answer, row.changed.by) == ("kept", "A typed ruling.", "edit:e1")
    assert (project.workbench.seq, said_by_the_log(project)) == (
        seq + 1, [(f"case:{row.id}", "in", None), (f"claim:{row.id}/a", "in", None)])

    taken = call(studio, "POST", commit, {**other, "base": seq + 1})
    again = landed(edit(studio, project, second, "e1", answer="A typed ruling."))

    assert (taken[0], again.receipt.seq, of_family(again.stream, eighth.family).state) == (200, seq + 1, "out")
    assert (store.revisions(folder_of(home, project)), records(home, project), studio_view(studio, project).to_land) == (
        [0, 1], ["edit:e1"], 0)


@pytest.mark.parametrize("judged_first", [False, True])
def test_no_proposal_takes_the_place_of_a_landing_that_waits(opening, home, monkeypatch, judged_first):
    studio, project, second, _, seq = a_judged_set(opening, judged_first)
    run_job(project, "generate", id="more", count=2)
    studio, project = cut_short(opening, studio, project, second, monkeypatch)

    refused = post(studio, project, "proposal", {"job": "more"})
    waits = studio_view(studio, project).to_land
    landing = landed(post(studio, project, "land"))

    row = of_family(landing.stream, second.family)
    assert (refused, waits) == ((409, {"say": "An earlier change of yours is still being saved. Try again in a moment."}), 1)
    assert (landing.receipt.seq, row.state, row.example.answer, records(home, project)) == (
        seq + 1, "kept", "A typed ruling.", ["edit:e1"])
    assert post(studio, project, "proposal", {"job": "more"})[0] == 200


@pytest.mark.parametrize("judged_first", [False, True])
@pytest.mark.parametrize("how", ["answers 500 after it saved", "raises after it saved", "answers 500 and saved nothing",
                                 "the engine cannot sync its log"])
def test_a_landing_whose_commit_gave_no_clear_answer_keeps_its_revision_and_the_next_request_settles_it(
        opening, home, monkeypatch, how, judged_first):
    studio, project, second, _, seq = a_judged_set(opening, judged_first)
    saved = how in ("answers 500 after it saved", "raises after it saved")
    commit = server._commit

    def unclear(project, change):
        if saved:
            commit(project, change)
        if how == "raises after it saved":
            raise OSError("disk")
        return UNCLEAR

    def no_sync(file):
        raise OSError("disk")

    with monkeypatch.context() as patch:
        if how == "the engine cannot sync its log":
            # The engine's own answer: it cuts the line back, cannot sync that either, and takes no change after it.
            patch.setattr(session, "_sync", no_sync)
        else:
            patch.setattr(server, "_commit", unclear)
        answer = edit(studio, project, second, "e1", answer="A typed ruling.")
    view = studio_view(studio, project)
    landing = landed(post(studio, project, "land"))
    again = landed(edit(studio, project, second, "e1", answer="A typed ruling."))

    row = of_family(again.stream, second.family)
    assert (answer, view.to_land) == (UNSURE, 0 if saved else 1)
    assert (landing.receipt is None, again.receipt.seq, project.workbench.seq) == (saved, seq + 1, seq + 1)
    assert (row.state, row.example.answer, records(home, project), store.revisions(folder_of(home, project))) == (
        "kept", "A typed ruling.", ["edit:e1"], [0, 1])
    studio.close()
    studio = opening()
    assert of_family(stream(studio, studio.project(project.id)), second.family) == row


@pytest.mark.parametrize("judged_first", [False, True])
def test_a_waiting_landing_whose_commit_gives_no_clear_answer_still_waits(opening, home, monkeypatch, judged_first):
    studio, project, second, eighth, seq = a_judged_set(opening, judged_first)
    studio, project = cut_short(opening, studio, project, second, monkeypatch)
    other = {"id": "other", "base": seq, "judgements": [{"item": f"claim:{eighth.id}/a", "decision": "out", "text": "dull"}]}

    with monkeypatch.context() as patch:
        patch.setattr(server, "_commit", lambda project, change: UNCLEAR)
        answers = [post(studio, project, "land"), call(studio, "POST", f"/p/{project.id}/api/commit", other)[:2]]
    view = studio_view(studio, project)
    landing = landed(post(studio, project, "land"))

    row = of_family(landing.stream, second.family)
    assert (answers, view.to_land) == ([UNSURE, UNSURE], 1)
    assert (landing.receipt.seq, row.state, row.example.answer, records(home, project)) == (
        seq + 1, "kept", "A typed ruling.", ["edit:e1"])
    assert of_family(landing.stream, eighth.family).state == "check"


def fails_after_the_append(patch, seq: int, error: Exception) -> None:
    """The engine writes the log line of change `seq`, takes it into its state and then fails, as a fault after the
    append would. Its commit route answers that as it answers a change it refused: 422 or 404."""
    receipt = session.Workbench._receipt

    def fails(self, at, repair=False):
        if at == seq:
            raise error
        return receipt(self, at, repair)

    patch.setattr(session.Workbench, "_receipt", fails)


def pools(home, project) -> int:
    """The pool snapshots the engine can open."""
    return len(list((folder_of(home, project) / "workbench").glob("pool.*.json")))


@pytest.mark.parametrize("judged_first", [False, True])
@pytest.mark.parametrize("error", [ValueError("post-append"), KeyError("post-append")], ids=["422", "404"])
def test_a_landing_whose_line_the_log_holds_keeps_its_revision_though_the_engine_answered_a_refusal(
        opening, home, monkeypatch, error, judged_first):
    studio, project, second, _, seq = a_judged_set(opening, judged_first)

    with monkeypatch.context() as patch:
        fails_after_the_append(patch, seq + 1, error)
        answer = edit(studio, project, second, "e1", answer="A typed ruling.")
    view = studio_view(studio, project)
    again = landed(edit(studio, project, second, "e1", answer="A typed ruling."))

    row = of_family(again.stream, second.family)
    assert (answer, view.to_land) == (UNSURE, 0)
    assert (again.receipt.seq, project.workbench.seq, row.state, row.example.answer) == (
        seq + 1, seq + 1, "kept", "A typed ruling.")
    assert (records(home, project), store.revisions(folder_of(home, project)), pools(home, project)) == (["edit:e1"], [0, 1], 2)
    studio.close()
    studio = opening()
    assert of_family(stream(studio, studio.project(project.id)), second.family) == row


@pytest.mark.parametrize("judged_first", [False, True])
@pytest.mark.parametrize("route", ["land", "commit"])
def test_a_waiting_landing_whose_line_the_log_holds_keeps_its_revision_though_the_engine_answered_a_refusal(
        opening, home, monkeypatch, route, judged_first):
    studio, project, second, eighth, seq = a_judged_set(opening, judged_first)
    studio, project = cut_short(opening, studio, project, second, monkeypatch)
    other = {"id": "other", "base": seq, "judgements": [{"item": f"claim:{eighth.id}/a", "decision": "out", "text": "dull"}]}

    with monkeypatch.context() as patch:
        fails_after_the_append(patch, seq + 1, ValueError("post-append"))
        answer = post(studio, project, "land") if route == "land" else call(
            studio, "POST", f"/p/{project.id}/api/commit", other)[:2]
    view = studio_view(studio, project)
    row = of_family(stream(studio, project), second.family)

    assert (answer, view.to_land) == (UNSURE, 0)
    assert (project.workbench.seq, row.state, row.example.answer, row.changed.by) == (
        seq + 1, "kept", "A typed ruling.", "edit:e1")
    assert (records(home, project), store.revisions(folder_of(home, project)), pools(home, project)) == (["edit:e1"], [0, 1], 2)
    studio.close()
    studio = opening()
    assert of_family(stream(studio, studio.project(project.id)), second.family) == row


REFUSAL = (409, b'{"reason": "stale", "say": "Refresh the workbench and review this change again."}')
"""What the engine's commit route answers to a change it did not write."""


@pytest.mark.parametrize("judged_first", [False, True])
def test_a_landing_the_engine_refused_and_the_log_does_not_hold_is_dropped_with_its_pool(opening, home, monkeypatch, judged_first):
    studio, project, second, _, seq = a_judged_set(opening, judged_first)
    before = stream(studio, project)

    with monkeypatch.context() as patch:
        patch.setattr(server, "_commit", lambda project, change: REFUSAL)
        answer = edit(studio, project, second, "e1", answer="A typed ruling.")

    assert answer == (409, {"say": "Refresh the workbench and review this change again."})
    assert (stream(studio, project), project.workbench.seq, studio_view(studio, project).to_land) == (before, seq, 0)
    assert (records(home, project), store.revisions(folder_of(home, project)), pools(home, project)) == ([], [0], 1)
    assert landed(edit(studio, project, second, "e1", answer="A typed ruling.")).receipt.seq == seq + 1


@pytest.mark.parametrize("judged_first", [False, True])
def test_a_waiting_landing_the_engine_refuses_and_the_log_does_not_hold_is_dropped_with_its_pool(
        opening, home, monkeypatch, judged_first):
    studio, project, second, _, seq = a_judged_set(opening, judged_first)
    studio, project = cut_short(opening, studio, project, second, monkeypatch)

    with monkeypatch.context() as patch:
        patch.setattr(server, "_commit", lambda project, change: REFUSAL)
        landing = landed(post(studio, project, "land"))

    row = of_family(landing.stream, second.family)
    assert (landing.receipt, row.id, row.example.answer, project.workbench.seq) == (None, second.id, second.example.answer, seq)
    assert (records(home, project), store.revisions(folder_of(home, project)), pools(home, project)) == ([], [0], 1)


MAY_BE_SAVED = (500, {"say": "The change may or may not have been saved: disk. Stop the workbench and start it again "
                             "to see which."})


def a_proposal_that_waits(opening):
    """A set with the proposal of the old flow that the job `notes` made, and a second finished job `more`."""
    studio = opening()
    project = new_set(studio)
    second = at_slot(stream(studio, project), 2)
    note(project, "lesson: difficulty=easy")
    run_job(project, "revise", id="notes")
    run_job(project, "generate", id="more", count=2)
    return studio, project, second, project.offer(Offer(job="notes")).proposal


def next_request(studio, project, second, then: str) -> tuple:
    if then == "land":
        return post(studio, project, "land")
    if then == "discard":
        return post(studio, project, "proposal", {"job": "notes", "parts": []})
    if then == "another proposal":
        return post(studio, project, "proposal", {"job": "more"})
    return post(studio, project, "say", {"id": "s1", "text": "why is this one hard?", "scope": "one", "target": second.id})


def applied(home, studio, project) -> tuple:
    """What an eval set shows when the proposal of `notes` is its version: the log, the lesson, no proposal, the files."""
    project = studio.project(project.id)
    view = studio_view(studio, project)
    return (project.workbench.seq, len(project.workbench.policy().rules), view.proposal, view.project.examples,
            store.revisions(folder_of(home, project)), pools(home, project))


@pytest.mark.parametrize("then", ["land", "discard", "say"])
@pytest.mark.parametrize("how", ["answers that it may be saved", "raises after the line is written",
                                 "answers as for a request it cannot read"])
def test_a_proposal_whose_line_reached_the_log_stays_when_the_commit_route_gave_no_clear_answer(
        opening, home, monkeypatch, how, then):
    """The page applies a proposal of the old flow. The engine writes the whole line and cannot say so. The request
    after it reads the log again, so it does not take the proposal for one that still waits."""
    studio, project, second, waiting = a_proposal_that_waits(opening)
    commit = f"/p/{project.id}/api/commit"

    def fails(*args):
        raise OSError("disk")

    def breaks(self, entry, state):
        raise TypeError("after the line")

    with monkeypatch.context() as patch:
        if how == "answers that it may be saved":
            # The sync fails, and so does cutting the line back: the engine stops with the line in its log.
            patch.setattr(session, "_sync", fails)
            patch.setattr(session.os, "ftruncate", fails)
            assert call(studio, "POST", commit, waiting.change)[:2] == MAY_BE_SAVED
        elif how == "raises after the line is written":
            patch.setattr(session.Workbench, "_record", breaks)
            with pytest.raises(TypeError):
                call(studio, "POST", commit, waiting.change)
        else:
            # The engine gives 422 for a ValueError, wherever it came from.
            patch.setattr(session.Workbench, "_record", lambda self, entry, state: int("after the line"))
            assert call(studio, "POST", commit, waiting.change)[0] == 422
    after = next_request(studio, project, second, then)

    assert (after[0], landed(after).receipt if then == "land" else None) == ({"land": 200, "discard": 200, "say": 202}[then], None)
    assert applied(home, studio, project) == (2, 1, None, 8, [0, 1], 2)
    studio.close()
    assert applied(home, opening(), project) == (2, 1, None, 8, [0, 1], 2)


@pytest.mark.parametrize("then", ["land", "discard", "another proposal", "say"])
def test_a_proposal_whose_line_the_log_holds_is_not_deleted_though_the_commit_route_answered_a_refusal(
        opening, home, monkeypatch, then):
    """The engine writes the line, fails before it takes the change into its own history, and answers as it does when
    it refuses a change. The app keeps the engine open after a refusal, so the engine's history is behind its log.
    Every request that would delete the proposal's version asks the log first."""
    studio, project, second, waiting = a_proposal_that_waits(opening)

    def breaks(self, entry, state):
        raise session.Refused(session.Refusal(reason="stale", say="after the line"))

    with monkeypatch.context() as patch:
        patch.setattr(session.Workbench, "_record", breaks)
        answer = call(studio, "POST", f"/p/{project.id}/api/commit", waiting.change)[:2]
    after = next_request(studio, project, second, then)

    assert ((answer[0], answer[1]["say"]), after) == ((409, "after the line"), UNSURE)
    assert applied(home, studio, project) == (2, 1, None, 8, [0, 1], 2)
    studio.close()
    assert applied(home, opening(), project) == (2, 1, None, 8, [0, 1], 2)


@pytest.mark.parametrize("fault", ["cannot be read", "cannot be seen", "is not a log"])
def test_a_landing_the_engine_refused_stays_while_the_log_cannot_be_read_and_the_next_request_finishes_it(
        opening, home, monkeypatch, fault):
    studio, project, second, _, seq = a_judged_set(opening, judged_first=True)
    read, exists = Path.read_bytes, Path.exists

    def unreadable(path):
        if path.name != "log.jsonl":
            return read(path)
        if fault != "is not a log":
            raise PermissionError("disk")
        return b"{}\n"

    with monkeypatch.context() as patch:
        patch.setattr(server, "_commit", lambda project, change: REFUSAL)
        patch.setattr(Path, "read_bytes", unreadable)
        if fault == "cannot be seen":
            # Some runtimes say of a file they may not look at that it is not there.
            patch.setattr(Path, "exists", lambda path: path.name != "log.jsonl" and exists(path))
        answer = edit(studio, project, second, "e1", answer="A typed ruling.")
    kept = (store.revisions(folder_of(home, project)), pools(home, project), studio_view(studio, project).to_land)
    landing = landed(post(studio, project, "land"))

    row = of_family(landing.stream, second.family)
    assert (answer, kept) == (UNSURE, ([0, 1], 2, 1))
    assert (landing.receipt.seq, row.state, row.example.answer, records(home, project)) == (
        seq + 1, "kept", "A typed ruling.", ["edit:e1"])


def test_a_commit_the_engine_saved_or_refused_leaves_the_engine_open(opening):
    """Only an answer nobody can read makes the app read the whole log again."""
    studio = opening()
    project = new_set(studio)
    eighth = at_slot(stream(studio, project), 8)
    engine, commit = project.workbench, f"/p/{project.id}/api/commit"
    change = {"id": "one", "base": 0, "judgements": [{"item": f"claim:{eighth.id}/a", "decision": "out", "text": "dull"}]}

    saved = call(studio, "POST", commit, change)
    refused = call(studio, "POST", commit, {**change, "id": "two"})

    assert (saved[0], refused[0], refused[1]["reason"], project.workbench is engine) == (200, 409, "stale", True)


@pytest.mark.parametrize("error, status", [(ValueError("after the line"), 422), (KeyError("after the line"), 404)])
def test_a_commit_the_engine_answers_with_an_error_after_its_line_is_written_is_not_written_twice(
        opening, home, monkeypatch, error, status):
    """The engine can fail after it wrote the line, and answer as for a request it could not read."""
    studio = opening()
    project = new_set(studio)
    eighth = at_slot(stream(studio, project), 8)
    engine, commit = project.workbench, f"/p/{project.id}/api/commit"
    change = {"id": "one", "base": 0, "judgements": [{"item": f"claim:{eighth.id}/a", "decision": "out", "text": "dull"}]}

    def breaks(self, entry, state):
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(session.Workbench, "_record", breaks)
        first = call(studio, "POST", commit, change)[0]
    again = call(studio, "POST", commit, change)

    lines = (folder_of(home, project) / "workbench" / "log.jsonl").read_text().splitlines()
    assert (first, project.workbench is engine, again[0], again[1].get("seq"), len(lines)) == (status, False, 200, 1, 1)
