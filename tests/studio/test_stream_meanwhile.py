"""What the expert does while the model works stands (STREAM.md, invariant S): a result leaves a family that was
judged, edited or restored after its instruction saw it."""

from __future__ import annotations

from datetime import UTC, datetime

from evalminer.studio import sheet
from evalminer.workbench.model import Judgement
from tests.studio.conftest import fake
from tests.studio.test_stream import at_slot, edit, folder_of, landed, of_family, post, records, say, settle, stream
from tests.studio.test_stream_kept import judges, keep, leave_out
from tests.studio.test_stream_said import a_set
from tests.studio.test_stream_sheet import after, row


def test_a_pass_through_the_set_leaves_what_the_expert_judged_while_it_ran_and_changes_the_rest(opening, home):
    studio, project = a_set(opening, fake(sleep=250))
    view = stream(studio, project)
    first, second, fourth = (at_slot(view, n) for n in (1, 2, 4))

    say(studio, project, "all", "every ; append: checked")
    judges(studio, project, Judgement(item=f"claim:{second.id}/a", decision="in", edits={"area": "west"}))
    leave_out(studio, project, fourth, "too easy")
    after_it = settle(studio, project)

    whole = after_it.said[0]
    now = [of_family(after_it, one.family) for one in (first, second, fourth)]
    assert (whole.state, whole.changed, whole.skipped, whole.unkept) == ("landed", 9, 2, 0)
    assert [(one.id == was.id, one.state, one.example.answer) for one, was in zip(now, (first, second, fourth))] == [
        (False, "check", f"{first.example.answer} checked"), (True, "kept", second.example.answer),
        (True, "out", fourth.example.answer)]
    assert (now[1].example.tags["area"], now[2].why) == ("west", "You left this example out.")
    assert sum(one.example.answer.endswith(" checked") for one in after_it.rows) == 9


def test_a_pass_through_the_set_leaves_an_example_the_expert_edited_and_put_back_while_it_ran(opening, home):
    """The id of the row is the same again, by a second edit or by an undo, and the expert still had it in hand."""
    studio, project = a_set(opening, fake(sleep=250))
    view = stream(studio, project)
    second, fifth = at_slot(view, 2), at_slot(view, 5)
    keep(studio, project, second)
    kept = of_family(stream(studio, project), second.family)

    say(studio, project, "all", "every ; append: checked")
    typed = of_family(landed(edit(studio, project, kept, "e1", answer="A typed ruling.")).stream, second.family)
    back = of_family(landed(edit(studio, project, typed, "e2", answer=second.example.answer)).stream, second.family)
    landed(edit(studio, project, fifth, "e3", answer="Another typed ruling."))
    undone = of_family(landed(post(studio, project, "undo", {"id": "edit:e3"})).stream, fifth.family)
    after_it = settle(studio, project)

    whole, now = after_it.said[0], of_family(after_it, second.family)
    assert (back.id, back.changed.how, undone.id, undone.state) == (second.id, "restored", fifth.id, "check")
    assert (now.id, now.state, now.example.answer, now.changed.by) == (second.id, "kept", second.example.answer, "edit:e2")
    fifth_now = of_family(after_it, fifth.family)
    assert (fifth_now.id, fifth_now.state, fifth_now.example, fifth_now.changed) == (fifth.id, "check", fifth.example, None)
    assert (whole.state, whole.changed, whole.skipped) == ("landed", 9, 2)
    assert records(home, project) == ["edit:e1", "edit:e2", "edit:e3", "undo:edit:e3", "all"]


def test_a_result_for_one_example_the_expert_judged_while_the_model_worked_fails_and_the_judgement_stands(opening, home):
    studio, project = a_set(opening, fake(sleep=300))
    second = at_slot(stream(studio, project), 2)

    say(studio, project, "s1", "rewrite: alpha", second.id)
    leave_out(studio, project, second, "too easy")
    after_it = settle(studio, project)

    now = of_family(after_it, second.family)
    assert [(one.state, one.say) for one in after_it.said] == [
        ("failed", "This example was changed or judged while the model worked, so nothing was changed. Say it again.")]
    assert (now.id, now.state, now.why, now.example.answer, records(home, project)) == (
        second.id, "out", "You left this example out.", second.example.answer, [])
    # It ended when the model was done. The refusal at the landing came later, and does not move that time.
    done, refused = ((folder_of(home, project) / "studio" / "said" / "s1" / name).stat().st_mtime
                     for name in ("draft.json", "refused.json"))
    assert (after_it.said[0].ended, done < refused) == (datetime.fromtimestamp(done, UTC), True)


def test_a_result_for_one_example_the_expert_put_back_into_the_set_while_the_model_worked_fails(opening, home):
    """The undo of a drop is one landing, and it leaves the id of the row as it was."""
    studio, project = a_set(opening, fake(sleep=300))
    sixth = at_slot(stream(studio, project), 6)
    say(studio, project, "drop", "every ; drop [only breaks thirds]")
    out = of_family(settle(studio, project), sixth.family)

    say(studio, project, "s1", "rewrite: alpha", sixth.id)
    back = of_family(landed(post(studio, project, "undo", {"id": "drop"})).stream, sixth.family)
    after_it = settle(studio, project)

    now = of_family(after_it, sixth.family)
    assert (out.id, out.state, back.id, back.state) == (sixth.id, "out", sixth.id, "check")
    assert [(one.id, one.state, one.say) for one in after_it.said] == [
        ("drop", "undone", "Taken back on 4 examples."),
        ("s1", "failed", "This example was changed or judged while the model worked, so nothing was changed. Say it again.")]
    assert (now.id, now.state, now.example, records(home, project)) == (
        sixth.id, "check", sixth.example, ["drop", "undo:drop"])


def test_a_result_leaves_a_family_judged_or_landed_on_after_its_author_saw_it_and_typed_text_always_lands():
    """`saw` is the log seq and the revision the instruction was frozen at. Typed text carries none."""
    a, b, c, d = (row(name) for name in "abcd")
    judged = {"claim:a/a": (4, "in", {}), "case:b": (5, "out", {}), "claim:c/a": (3, "in", {})}
    touched = {"c": 2, "d": 3}
    model = sheet.Result(by="s1", every=True, saw=(3, 2), rows=tuple(after(one, f"{one.id}2") for one in (a, b, c, d)),
                         dropped=())
    drops = sheet.Result(by="s2", every=True, saw=(3, 2), dropped=("d",))
    typed = sheet.Result(by="edit:e1", typed=True, family="a", rows=(after(a, "a3", origin="edited"),))
    blind = sheet.Result(by="s3", every=True, rows=(after(b, "b3"),))

    rows, _, landed = sheet.land([a, b, c, d], (), judged, [model, drops, typed, blind], touched=touched)

    assert [one.id for one in rows] == ["a", "a3", "b", "b3", "c", "c2", "d"]
    assert [(one.by, [swap.new for swap in one.swaps], one.skipped) for one in landed] == [
        ("s1", ["c2"], 3), ("s2", [], 1), ("edit:e1", ["a3"], 0), ("s3", ["b3"], 0)]
