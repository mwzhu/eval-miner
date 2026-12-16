"""Instructions of the stream (STREAM.md): what the model may change, the order they run in, and what survives a restart."""

from __future__ import annotations

import time

import pytest

from evalminer.studio import project as studio_project, said, store
from evalminer.studio.model import BriefLine, Changed, Pref, PrefView, Say, StreamView
from evalminer.studio.project import Project
from tests.studio.conftest import answers, calls, fake, judge, new_set
from tests.studio.test_stream import (Crash, at_slot, edit, folder_of, landed, of_family, post, records, said_by_the_log,
                                      say, settle, stream, studio_view)


def states(view: StreamView) -> list[tuple[str, str]]:
    return [(one.id, one.state) for one in view.said]


def asked(log, purpose: str = "studio.instruct") -> list[dict]:
    """The model calls of one purpose that started, oldest first."""
    return [c for c in calls(log) if c["purpose"] == purpose and c["event"] == "start"]


def until(check, seconds: float = 20.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = check()
        if found:
            return found
        time.sleep(0.01)
    raise AssertionError("it did not happen")


def test_an_instruction_about_one_example_rewrites_it_and_leaves_the_new_text_unjudged(opening, home, tmp_path):
    """Invariant T through the routes: the landing takes the keep of the old text back and judges nothing in."""
    log = tmp_path / "calls.jsonl"
    studio = opening(fake(log=log))
    project = new_set(studio)
    second = at_slot(stream(studio, project), 2)
    judge(project, f"claim:{second.id}/a", "in")
    kept = of_family(stream(studio, project), second.family)
    words = "rewrite: shorter [difficulty=hard] [remember Keep answers short.]"

    status, body = say(studio, project, "s1", words, second.id)
    sent = StreamView.model_validate(body)
    again = say(studio, project, "s1", words, second.id)
    after = settle(studio, project)

    row = of_family(after, second.family)
    assert (status, again[0], states(sent), of_family(sent, second.family).working) == (202, 202, [("s1", "running")], ("s1",))
    assert (sent.said[0].scope, sent.said[0].target, sent.said[0].family) == ("one", second.id, second.family)
    assert (kept.state, row.state, row.example.answer, row.example.input) == (
        "kept", "check", "Said: shorter", second.example.input)
    assert row.example.tags == {"difficulty": "hard", "area": "south"}
    assert row.changed == Changed(by="s1", how="rewritten", say=words, before=kept.example, undo=True, was_kept=True)
    assert said_by_the_log(project) == [(f"claim:{second.id}/a", "out", 1)]
    answer = next(one for one in answers(project) if one.key == f"claim:{row.id}/a")
    assert (answer.facets["origin"], answer.facets["answer check"], answer.outcome.by) == ("rewritten", "not checked", "mined")
    done = after.said[0]
    assert (done.state, done.say, done.changed, done.added, done.dropped, done.skipped, done.undo, done.done, done.of) == (
        "landed", "Done: rewrite shorter", 1, 0, 0, 0, True, 0, 0)
    assert (after.prefs, records(home, project), project.view().project.examples) == (
        (Pref(id="s1", say="Keep answers short."),), ["s1"], 11)
    prompts = [c["prompt"] for c in asked(log)]
    assert len(prompts) == 1
    assert f"=== INSTRUCTION\n{words}\n" in prompts[0] and "=== STATE\nthe expert kept it\n" in prompts[0]


def test_a_question_is_answered_and_changes_nothing(opening, home):
    studio = opening()
    project = new_set(studio)
    before = stream(studio, project)

    say(studio, project, "s1", "why is this one hard?", at_slot(before, 2).id)
    after = settle(studio, project)

    assert [(one.state, one.say, one.changed, one.undo) for one in after.said] == [
        ("answered", "Nothing to change: why is this one hard?", 0, False)]
    assert (after.rows, store.revisions(folder_of(home, project)), studio_view(studio, project).to_land) == (before.rows, [0], 0)
    assert landed(post(studio, project, "land")).receipt is None


def test_an_instruction_that_cannot_be_taken_is_refused_with_a_sentence(opening, tmp_path):
    log = tmp_path / "calls.jsonl"
    first = opening(fake(log=log))
    project = new_set(first)
    second = at_slot(stream(first, project), 2)

    assert say(first, project, "a/b", "rewrite: x", second.id) == (422, {"say": "Choose an id of letters, digits, - and _."})
    assert say(first, project, "s1", "", second.id) == (422, {"say": "Invalid request. An instruction needs its words."})
    assert say(first, project, "s1", "x" * 2001, second.id) == (
        422, {"say": "Invalid text. String should have at most 2000 characters"})
    assert post(first, project, "say", {"id": "s1", "text": "x", "scope": "some"}) == (
        422, {"say": "Invalid scope. Input should be 'one', 'all' or 'new'"})
    assert say(first, project, "s1", "rewrite: x", "x-nope") == (
        409, {"say": "This example is no longer in the set. Open an example and say it again."})
    assert post(first, project, "say", {"id": "s1", "text": "rewrite: x", "scope": "one"})[0] == 409
    assert say(first, project, "s1", "rewrite: x", second.id)[0] == 202
    assert say(first, project, "s1", "rewrite: y", second.id) == (
        409, {"say": "This was already sent with other words, so it was not sent again. Type it again and send it."})
    settle(first, project)
    assert post(first, project, "undo", {"id": "nope"}) == (404, {"say": "There is no such change to take back."})
    assert post(first, project, "said/nope/stop") == (404, {"say": "There is no such instruction."})
    assert post(first, project, "prefs/nope/forget") == (404, {"say": "There is no such instruction."})
    assert len(asked(log)) == 1
    first.close()

    plain = opening(None)
    project = plain.project(project.id)
    row = at_slot(stream(plain, project), 3)
    assert say(plain, project, "s2", "rewrite: x", row.id) == (
        409, {"say": "The app was started without a model command. Importing, reviewing and exporting work."})
    assert landed(edit(plain, project, row, "e1", answer="A typed ruling.")).receipt.seq == 1
    assert landed(post(plain, project, "undo", {"id": "s1"})).receipt.seq == 2
    assert states(stream(plain, project)) == [("s1", "undone")]


def test_two_instructions_on_one_example_run_in_the_order_they_were_typed(opening, home, tmp_path):
    """Invariant O: the second waits for the first to land, and works on the text the first produced."""
    log = tmp_path / "calls.jsonl"
    studio, project = a_set(opening, fake(sleep=300, log=log))
    second = at_slot(stream(studio, project), 2)

    say(studio, project, "s1", "rewrite: alpha", second.id)
    sent = StreamView.model_validate(say(studio, project, "s2", "append: beta", second.id)[1])
    after = settle(studio, project)

    row = of_family(after, second.family)
    assert (states(sent), of_family(sent, second.family).working) == ([("s1", "running"), ("s2", "queued")], ("s1", "s2"))
    assert (states(after), records(home, project)) == ([("s1", "landed"), ("s2", "landed")], ["s1", "s2"])
    assert (row.example.answer, row.changed.by, row.changed.before.answer) == ("Said: alpha beta", "s2", "Said: alpha")
    assert ["answer: Said: alpha\n" in c["prompt"] for c in asked(log)] == [False, True]
    assert [one.undo for one in after.said] == [False, True]


def test_an_instruction_for_the_whole_set_leaves_what_an_edit_or_another_instruction_changed_meanwhile(opening, home, tmp_path):
    """Invariant S, and the whole-set pass: four calls at a time, progress counts, working marks, one landing."""
    log = tmp_path / "calls.jsonl"
    studio, project = a_set(opening, fake(sleep=250, log=log))
    view = stream(studio, project)
    first, second, third, fourth = (at_slot(view, n) for n in (1, 2, 3, 4))
    judge(project, f"claim:{third.id}/a", "in")
    judge(project, f"claim:{fourth.id}/a", "out")

    sent = StreamView.model_validate(say(studio, project, "all", "every ; append: checked")[1])
    going = until(lambda: next((v for v in [stream(studio, project)] if v.said[0].of == 11), None))
    typed = landed(edit(studio, project, first, "e1", answer="A typed ruling."))
    say(studio, project, "one", "rewrite: mine", second.id)
    # Both results wait, so the one for the whole set lands while the instruction about the second example is unfinished.
    until(lambda: studio_view(studio, project).to_land == 2)
    waiting = (records(home, project), project.workbench.seq, [row.example.answer for row in stream(studio, project).rows[1:]])
    after = landed(post(studio, project, "land")).stream

    # No job and no read lands anything. Only the page's `/land` does.
    assert waiting == (["edit:e1"], 3, [row.example.answer for row in view.rows[1:]])

    assert (sent.said[0].state, sent.said[0].scope, sent.said[0].family, going.said[0].state) == (
        "running", "all", None, "running")
    assert 1 <= sum("all" in row.working for row in going.rows) <= 10
    assert of_family(typed.stream, first.family).state == "kept"
    assert (states(after), records(home, project)) == ([("all", "landed"), ("one", "landed")], ["edit:e1", "all", "one"])
    whole = after.said[0]
    assert (whole.say, whole.changed, whole.skipped, whole.added, whole.dropped) == ("Going through every example.", 8, 2, 0, 0)
    now = [of_family(after, row.family) for row in (first, second, third, fourth)]
    assert [(row.example.answer, row.state) for row in now] == [
        ("A typed ruling.", "kept"), ("Said: mine", "check"), (f"{third.example.answer} checked", "check"),
        (fourth.example.answer, "out")]
    assert sum(row.example.answer.endswith(" checked") for row in after.rows) == 8
    assert of_family(after, at_slot(view, 7).family) == at_slot(view, 7)
    passes = [c for c in calls(log) if c["purpose"] == "studio.instruct" and "every ; append: checked" in c.get("prompt", "")]
    ends = {c["key"]: c["at"] for c in calls(log) if c["event"] == "end"}
    assert len(passes) == 10
    assert max(sum(other["at"] <= c["at"] < ends[other["key"]] for other in passes) for c in passes) == 4
    assert len(asked(log, "studio.route")) == 1


def test_an_instruction_for_the_whole_set_waits_until_no_other_instruction_is_unfinished(opening, home, tmp_path):
    log = tmp_path / "calls.jsonl"
    studio, project = a_set(opening, fake(sleep=300, log=log))
    second = at_slot(stream(studio, project), 2)

    say(studio, project, "s1", "retitle: Alpha title", second.id)
    sent = StreamView.model_validate(say(studio, project, "all", "add: 1 about corner cases")[1])
    late = StreamView.model_validate(say(studio, project, "s2", "append: beta", at_slot(sent, 3).id)[1])
    after = settle(studio, project)

    assert (states(sent), states(late)) == (
        [("s1", "running"), ("all", "queued")], [("s1", "running"), ("all", "queued"), ("s2", "running")])
    assert (states(after), len(after.rows)) == ([("s1", "landed"), ("all", "landed"), ("s2", "landed")], 13)
    route = asked(log, "studio.route")
    assert (len(route), "(in the set, not judged yet): Alpha title\n" in route[0]["prompt"]) == (1, True)


@pytest.mark.parametrize("decisions, told, stay", [
    (("out",), "Taken back on 5 examples. 1 added example stays as you judged it.", ["out"]),
    (("in", "out"), "Taken back on 4 examples. 2 added examples stay as you judged them.", ["kept", "out"]),
])
def test_an_instruction_for_the_whole_set_adds_and_drops_and_its_undo_puts_the_set_back(opening, home, decisions, told, stay):
    studio = opening()
    project = new_set(studio)
    before = stream(studio, project)
    third = at_slot(before, 3)
    judge(project, f"claim:{third.id}/a", "in")
    before = stream(studio, project)
    words = "every ; drop [only breaks thirds] ; add: 3 about harder rulings"

    say(studio, project, "all", words)
    after = settle(studio, project)

    whole = after.said[0]
    dropped = [of_family(after, at_slot(before, n).family) for n in (6, 9, 12)]
    added = after.rows[12:]
    assert (whole.state, whole.say, whole.changed, whole.added, whole.dropped, whole.skipped, whole.undo) == (
        "landed", "Going through every example. Writing 3 new examples.", 0, 3, 3, 0, True)
    assert [(row.state, row.why, row.changed) for row in dropped] == [
        ("out", f"Your instruction left this example out: “{words}”", None)] * 3
    assert (of_family(after, third.family).state, len(after.rows), [row.state for row in added]) == ("kept", 15, ["check"] * 3)
    assert [(row.changed.by, row.changed.how, row.changed.before, row.changed.say) for row in added] == [
        ("all", "added", None, words)] * 3
    assert (said_by_the_log(project), project.workbench.history()[-1].change.rebase is None) == ([], False)
    assert project.view().project.examples == 11

    for row, decision in zip(added, decisions):
        judge(project, f"claim:{row.id}/a", decision)
    undone = landed(post(studio, project, "undo", {"id": "all"}))

    assert [(one.state, one.say, one.undo) for one in undone.stream.said] == [("undone", told, False)]
    assert [(row.id, row.state, row.example) for row in undone.stream.rows[:12]] == [
        (row.id, row.state, row.example) for row in before.rows]
    assert [(row.id, row.state) for row in undone.stream.rows[12:]] == [(row.id, state) for row, state in zip(added, stay)]
    assert post(studio, project, "undo", {"id": "all"}) == (200, undone.model_dump(mode="json"))
    assert records(home, project) == ["all", "undo:all"]


def test_an_instruction_is_stopped_while_it_waits_or_runs_and_nothing_lands(opening, home):
    studio, project = a_set(opening, fake(sleep=400))
    before = stream(studio, project)
    second = at_slot(before, 2)
    say(studio, project, "s1", "rewrite: alpha", second.id)
    say(studio, project, "s2", "append: beta", second.id)

    first = StreamView.model_validate(post(studio, project, "said/s2/stop")[1])
    both = StreamView.model_validate(post(studio, project, "said/s1/stop")[1])
    again = post(studio, project, "said/s1/stop")

    assert (states(first), states(both), again[0]) == (
        [("s1", "running"), ("s2", "stopped")], [("s1", "stopped"), ("s2", "stopped")], 200)
    view = studio_view(studio, project)
    assert (view.working, view.to_land, stream(studio, project).rows, store.revisions(folder_of(home, project))) == (
        0, 0, before.rows, [0])


def test_a_result_for_text_that_changed_while_the_model_worked_fails_and_the_edit_stands(opening, home):
    studio, project = a_set(opening, fake(sleep=300))
    second = at_slot(stream(studio, project), 2)

    say(studio, project, "s1", "rewrite: alpha", second.id)
    typed = landed(edit(studio, project, second, "e1", answer="A typed ruling."))
    after = settle(studio, project)

    assert of_family(typed.stream, second.family).working == ("s1",)
    assert [(one.state, one.say) for one in after.said] == [
        ("failed", "This example was changed or judged while the model worked, so nothing was changed. Say it again.")]
    assert (of_family(after, second.family).example.answer, records(home, project)) == ("A typed ruling.", ["edit:e1"])


def test_an_instruction_sent_again_or_cut_short_by_a_restart_runs_once(opening, home, tmp_path):
    """Invariant I for `Say.id`: one instruction, one landing, and a finished model call is never made again."""
    log = tmp_path / "calls.jsonl"
    studio, project = a_set(opening, fake(sleep=400, log=log))
    view = stream(studio, project)
    second, third = at_slot(view, 2), at_slot(view, 3)
    say(studio, project, "cut", "rewrite: alpha", second.id)
    until(lambda: len(asked(log)) == 1)
    studio.close()

    studio = opening(fake(log=log))
    project = studio.project(project.id)
    assert states(stream(studio, project)) == [("cut", "running")]
    say(studio, project, "cut", "rewrite: alpha", second.id)
    say(studio, project, "kept", "rewrite: beta", third.id)
    until(lambda: studio_view(studio, project).to_land == 2)
    draft = folder_of(home, project) / "studio" / "said" / "kept" / "draft.json"
    draft.unlink()
    studio.close()

    studio = opening(fake(log=log))
    project = studio.project(project.id)
    say(studio, project, "kept", "rewrite: beta", third.id)
    after = settle(studio, project)
    say(studio, project, "cut", "rewrite: alpha", second.id)

    assert (states(after), sorted(records(home, project))) == ([("cut", "landed"), ("kept", "landed")], ["cut", "kept"])
    assert [of_family(after, row.family).example.answer for row in (second, third)] == ["Said: alpha", "Said: beta"]
    started = asked(log)
    ended = [c for c in calls(log) if c["purpose"] == "studio.instruct" and c["event"] == "end"]
    assert [("rewrite: alpha" in c["prompt"], "rewrite: beta" in c["prompt"]) for c in started] == [
        (True, False), (True, False), (False, True)]
    assert (len(ended), len({c["key"] for c in started})) == (2, 2)
    assert (stream(studio, project).rows, store.revisions(folder_of(home, project))) == (after.rows, [0, 1])


def test_a_preference_is_told_to_every_later_ask_until_it_is_forgotten_or_its_instruction_undone(opening, tmp_path):
    log = tmp_path / "calls.jsonl"
    studio = opening(fake(log=log))
    project = new_set(studio)
    second = at_slot(stream(studio, project), 2)

    say(studio, project, "p1", "what is this set about? [remember Keep answers short.]")
    say(studio, project, "p2", "rewrite: brief [remember Name the rule.]", second.id)
    after = settle(studio, project)
    assert say(studio, project, "s3", "append: more", of_family(after, second.family).id)[0] == 202
    settle(studio, project)

    assert (states(after), after.prefs) == (
        [("p1", "answered"), ("p2", "landed")], (Pref(id="p1", say="Keep answers short."), Pref(id="p2", say="Name the rule.")))
    assert studio_view(studio, project).brief[-2:] == (
        BriefLine(say="Preference: Keep answers short.", source="pref:p1"),
        BriefLine(say="Preference: Name the rule.", source="pref:p2"))
    told = "Preference: Keep answers short.\nPreference: Name the rule.\n=== "
    assert [told in c["prompt"] for c in asked(log)] == [False, True]
    # The Policy screen lists each one with the words it came from.
    assert studio_view(studio, project).prefs == (
        PrefView(id="p1", say="Keep answers short.", text="what is this set about? [remember Keep answers short.]", told=True),
        PrefView(id="p2", say="Name the rule.", text="rewrite: brief [remember Name the rule.]", told=True))

    forgot = StreamView.model_validate(post(studio, project, "prefs/p1/forget")[1])
    again = post(studio, project, "prefs/p1/forget")[0]
    after = studio_view(studio, project)
    kept, told_after = after.prefs, [line.source for line in after.brief if line.source.startswith("pref:")]
    landed(post(studio, project, "undo", {"id": "s3"}))
    undone = landed(post(studio, project, "undo", {"id": "p2"}))

    assert (forgot.prefs, undone.stream.prefs) == ((Pref(id="p2", say="Name the rule."),), ())
    # A line that is forgotten leaves the list and the brief together, and forgetting it again is accepted.
    assert ([pref.id for pref in kept], told_after, again) == (["p2"], ["pref:p2"], 200)
    assert studio_view(studio, project).prefs == ()
    assert [line.source for line in studio_view(studio, project).brief if line.source.startswith("pref:")] == []


def test_a_crash_while_an_instruction_is_stored_does_not_use_up_its_id(opening, home, monkeypatch):
    """The folder is there and said.json is not: the id is still free, and a note behind it is still offered."""
    studio = opening()
    project = new_set(studio)
    view = stream(studio, project)
    second, third = at_slot(view, 2), at_slot(view, 3)
    judge(project, f"claim:{second.id}/a", "out", "append: tighter")
    offer = Say(id="note-1-0", text="append: tighter", scope="one", target=second.id)

    def dies(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        raise Crash

    with monkeypatch.context() as patch:
        patch.setattr(said, "write_atomic", dies)
        for body in ({"id": "s1", "text": "rewrite: alpha", "scope": "one", "target": third.id}, offer.model_dump(mode="json")):
            with pytest.raises(Crash):
                post(studio, project, "say", body)
    left = sorted(path.name for path in (folder_of(home, project) / "studio" / "said").iterdir())
    offers = stream(studio, project).offers
    again = [say(studio, project, "s1", "rewrite: alpha", third.id), post(studio, project, "say", offer.model_dump(mode="json"))]
    after = settle(studio, project)

    assert (left, offers, [status for status, _ in again]) == (["note-1-0", "s1"], (offer,), [202, 202])
    assert (states(after), after.offers) == ([("s1", "landed"), ("note-1-0", "landed")], ())
    assert [of_family(after, row.family).example.answer for row in (second, third)] == [
        f"{second.example.answer} tighter", "Said: alpha"]


def test_reading_the_stream_never_starts_a_failed_instruction_again(opening, home, tmp_path, monkeypatch):
    """The model call fails after the read looked at the instruction and before it starts what waits."""
    log = tmp_path / "calls.jsonl"
    studio, project = a_set(opening, fake("broken", sleep=300, log=log))
    second = at_slot(stream(studio, project), 2)
    say(studio, project, "s1", "rewrite: alpha", second.id)
    failed = folder_of(home, project) / "studio" / "said" / "s1" / "error.json"
    look = Project._look

    def stale(self):
        seen = look(self)
        until(failed.exists)
        return seen

    with monkeypatch.context() as patch:
        patch.setattr(Project, "_look", stale)
        read = stream(studio, project)
    started = len(asked(log))
    time.sleep(0.5)

    assert (states(read), states(stream(studio, project)), len(asked(log)), failed.exists()) == (
        [("s1", "failed")], [("s1", "failed")], started, True)


def test_an_instruction_says_when_it_ended_and_says_the_same_after_a_restart(opening, home):
    studio, project = a_set(opening, fake(sleep=300))
    view = stream(studio, project)
    second, third = at_slot(view, 2), at_slot(view, 3)
    began = time.time()

    say(studio, project, "s1", "rewrite: alpha", second.id)
    say(studio, project, "s2", "append: beta", second.id)
    say(studio, project, "s3", "why is this one hard?", third.id)
    going = StreamView.model_validate(post(studio, project, "said/s3/stop")[1])
    after = settle(studio, project)
    ended = [one.ended for one in after.said]
    studio.close()
    studio = opening(fake())
    again = stream(studio, studio.project(project.id))

    assert [(one.id, one.state, one.ended is None) for one in going.said] == [
        ("s1", "running", True), ("s2", "queued", True), ("s3", "stopped", False)]
    assert (states(after), [one.ended for one in again.said]) == ([("s1", "landed"), ("s2", "landed"), ("s3", "stopped")], ended)
    assert began - 1 <= ended[2].timestamp() <= ended[0].timestamp() <= ended[1].timestamp() <= time.time() + 1
    assert going.said[2].ended == ended[2]


def test_the_stream_lists_every_instruction_at_work_and_only_the_ones_that_ended_last(opening, monkeypatch):
    """`w` and `q` were typed first and end last, so they are the two the list keeps, in the order they were typed."""
    monkeypatch.setattr(studio_project, "SAID_SHOWN", 2)
    studio, project = a_set(opening, fake(sleep=400))
    view = stream(studio, project)
    second = at_slot(view, 2)

    say(studio, project, "w", "rewrite: alpha", second.id)
    say(studio, project, "q", "append: beta", second.id)
    for n in (3, 4, 5):
        say(studio, project, f"s{n}", "why is this one hard?", at_slot(view, n).id)
        post(studio, project, f"said/s{n}/stop")
    listed = stream(studio, project)
    after = settle(studio, project)

    assert states(listed) == [("w", "running"), ("q", "queued"), ("s4", "stopped"), ("s5", "stopped")]
    assert states(after) == [("w", "landed"), ("q", "landed")]


def test_an_instruction_with_no_time_of_its_end_is_listed_by_when_it_was_sent(opening, home, monkeypatch):
    """`slow` was sent first and ended last. Once the file that says when it ended is gone, it ended as it was sent."""
    monkeypatch.setattr(studio_project, "SAID_SHOWN", 2)
    studio, project = a_set(opening, fake(sleep=300))
    view = stream(studio, project)

    say(studio, project, "slow", "rewrite: alpha", at_slot(view, 2).id)
    for n in (3, 4):
        say(studio, project, f"s{n}", "why is this one hard?", at_slot(view, n).id)
        post(studio, project, f"said/s{n}/stop")
    whole = settle(studio, project)
    (folder_of(home, project) / "studio" / "said" / "slow" / "draft.json").unlink()
    after = stream(studio, project)

    assert [(one.id, one.state, one.ended is None) for one in whole.said] == [("slow", "landed", False), ("s4", "stopped", False)]
    assert [(one.id, one.state, one.ended is None) for one in after.said] == [("s3", "stopped", False), ("s4", "stopped", False)]


def a_set(opening, cmd, **options):
    """A studio with `cmd` as its model, on a set the plain fake model wrote. So a slow model slows only the test's own calls."""
    first = opening()
    id = new_set(first).id
    first.close()
    studio = opening(cmd, **options)
    return studio, studio.project(id)
