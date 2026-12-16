"""A landing on an example the expert had kept (STREAM.md): the policy gains no exception, and the stream says the keep went."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from evalminer.studio import store
from evalminer.workbench.model import Change, Judgement
from tests.studio.conftest import call, new_set
from tests.studio.test_export import exported
from tests.studio.test_stream import at_slot, edit, folder_of, landed, of_family, post, said_by_the_log, say, settle, stream


def judges(studio, project, *judgements: Judgement) -> None:
    """One change through the route the page commits to."""
    change = Change(id=uuid.uuid4().hex, base=project.workbench.seq, judgements=judgements)
    assert call(studio, "POST", f"/p/{project.id}/api/commit", change)[0] == 200


def keep(studio, project, row) -> None:
    """Keep in set, as the page sends it: the answer and the example in one change."""
    judges(studio, project, Judgement(item=f"claim:{row.id}/a", decision="in"), Judgement(item=f"case:{row.id}", decision="in"))


def leave_out(studio, project, row, why: str) -> None:
    judges(studio, project, Judgement(item=f"claim:{row.id}/a", decision="out", text=why))


def exceptions(studio, project) -> tuple[int, list[tuple[str, list[str]]]]:
    """The special cases the health counts, and the policy's one-offs as (reason, item keys)."""
    health = call(studio, "GET", f"/p/{project.id}/api/state")[1]["health"]
    policy = call(studio, "GET", f"/p/{project.id}/api/policy")[1]
    return health["special_cases"], [(group["reason"], [row["key"] for row in group["rows"]]) for group in policy["one_offs"]]


def stored_as_before(folder: Path) -> int:
    """Rewrite every stored pool as the build before the marking stored it: the answer of a replaced row carries its
    row's own status. Returns how many stored answers that changed."""
    changed = 0
    for n in store.revisions(folder):
        revision = store.read_revision(folder, n)
        rows = {row.id: row for row in revision.rows}
        for path in (folder / "studio" / "rev" / f"{n:04d}" / "pool.json",
                     folder / "workbench" / f"pool.{revision.fingerprint}.json"):
            pool = json.loads(path.read_text())
            for item in pool["items"].values():
                if item["mined_why"] == "replaced":
                    row = rows[item["episode_id"]]
                    item["mined"], item["mined_why"] = row.status, row.why if row.status == "out" else ""
                    changed += 1
            path.write_text(json.dumps(pool))
    return changed


def test_a_rewrite_of_kept_examples_and_its_undo_leave_the_experts_exceptions_as_they_were(opening):
    """The landing's "out" on the old text stays in the log, and is no leave-out of the expert's."""
    studio = opening()
    project = new_set(studio)
    view = stream(studio, project)
    second, fourth, fifth = (at_slot(view, n) for n in (2, 4, 5))
    keep(studio, project, second)
    keep(studio, project, fifth)
    leave_out(studio, project, fourth, "too easy")
    before = exceptions(studio, project)

    say(studio, project, "all", "every ; append: checked")
    after = settle(studio, project)
    rewritten, taken_back = exceptions(studio, project), said_by_the_log(project)
    undone = landed(post(studio, project, "undo", {"id": "all"})).stream
    back, given_back = exceptions(studio, project), said_by_the_log(project)

    assert before == (1, [("too easy", [f"claim:{fourth.id}/a"])])
    assert (rewritten, back) == (before, before)
    assert taken_back == [(f"claim:{second.id}/a", "out", 1), (f"claim:{fifth.id}/a", "out", 2)]
    assert given_back == [(f"claim:{second.id}/a", "in", 4), (f"claim:{fifth.id}/a", "in", 4)]
    assert [(of_family(after, row.family).state, of_family(after, row.family).example.answer) for row in (second, fifth)] == [
        ("check", f"{second.example.answer} checked"), ("check", f"{fifth.example.answer} checked")]
    assert [(of_family(undone, row.family).id, of_family(undone, row.family).state) for row in (second, fifth)] == [
        (second.id, "kept"), (fifth.id, "kept")]
    assert (of_family(after, fourth.family), project.view().project.examples) == (of_family(view, fourth.family).model_copy(
        update={"state": "out", "why": "You left this example out."}), 10)


def test_a_typed_edit_of_a_kept_example_and_its_undo_leave_the_experts_exceptions_as_they_were(opening):
    studio = opening()
    project = new_set(studio)
    view = stream(studio, project)
    second, fourth = at_slot(view, 2), at_slot(view, 4)
    keep(studio, project, second)
    leave_out(studio, project, fourth, "too easy")
    before = exceptions(studio, project)

    typed = landed(edit(studio, project, of_family(stream(studio, project), second.family), "e1", answer="A typed ruling."))
    edited = exceptions(studio, project)
    undone = landed(post(studio, project, "undo", {"id": "edit:e1"}))
    back = exceptions(studio, project)

    assert (before, edited, back) == ((1, [("too easy", [f"claim:{fourth.id}/a"])]),) * 3
    assert (of_family(typed.stream, second.family).state, of_family(undone.stream, second.family).id) == ("kept", second.id)


def test_leaving_out_the_text_a_model_wrote_is_the_experts_exception(opening):
    studio = opening()
    project = new_set(studio)
    second = at_slot(stream(studio, project), 2)
    keep(studio, project, second)
    say(studio, project, "s1", "rewrite: shorter", second.id)
    new = of_family(settle(studio, project), second.family)

    leave_out(studio, project, new, "still wrong")

    assert exceptions(studio, project) == (1, [("still wrong", [f"claim:{new.id}/a"])])


def test_a_keep_on_the_example_alone_is_taken_back_without_a_judgement(opening):
    """With its answer replaced the old example is out as empty, so the landing says nothing about it."""
    studio = opening()
    project = new_set(studio)
    second = at_slot(stream(studio, project), 2)
    judges(studio, project, Judgement(item=f"case:{second.id}", decision="in"))
    kept = of_family(stream(studio, project), second.family).state

    say(studio, project, "s1", "rewrite: shorter", second.id)
    after = settle(studio, project)
    row = of_family(after, second.family)
    rewritten = (exceptions(studio, project), said_by_the_log(project), project.view().project.examples)
    undone = of_family(landed(post(studio, project, "undo", {"id": "s1"})).stream, second.family)

    assert (kept, row.state, row.changed.was_kept, after.said[0].unkept) == ("kept", "check", True, 1)
    assert rewritten == ((0, []), [], 11)
    assert (undone.id, undone.state, exceptions(studio, project), said_by_the_log(project)) == (second.id, "kept", (0, []), [])


def test_a_rewrite_by_a_model_says_the_expert_had_kept_the_earlier_text_and_a_typed_edit_never_does(opening):
    studio = opening()
    project = new_set(studio)
    view = stream(studio, project)
    second, third, fifth = (at_slot(view, n) for n in (2, 3, 5))
    keep(studio, project, second)
    keep(studio, project, fifth)

    typed = landed(edit(studio, project, of_family(stream(studio, project), fifth.family), "e1", answer="A typed ruling.")).stream
    say(studio, project, "one", "rewrite: shorter", third.id)
    alone = settle(studio, project)
    say(studio, project, "all", "every ; append: checked")
    after = settle(studio, project)

    assert (of_family(typed, fifth.family).state, of_family(typed, fifth.family).changed.was_kept) == ("kept", False)
    assert (of_family(alone, third.family).changed.was_kept, alone.said[0].unkept) == (False, 0)
    assert [(one.id, one.changed, one.unkept) for one in after.said] == [("one", 1, 0), ("all", 11, 2)]
    assert [(row.example.title.rsplit("-", 1)[-1], row.state) for row in after.rows if row.changed and row.changed.was_kept] == [
        ("2", "check"), ("5", "check")]


def test_an_eval_set_stored_before_replaced_rows_were_marked_opens_and_takes_a_landing(opening, home):
    """The stored pools of old revisions are read as they are. The next landing marks every replaced row."""
    studio = opening()
    project = new_set(studio)
    view = stream(studio, project)
    second, fifth = at_slot(view, 2), at_slot(view, 5)
    keep(studio, project, second)
    keep(studio, project, fifth)
    say(studio, project, "s1", "rewrite: shorter", second.id)
    was = settle(studio, project)
    marked = (exceptions(studio, project), exported(project)["examples.jsonl"].read_text())
    studio.close()
    assert stored_as_before(folder_of(home, project)) == 2

    studio = opening()
    project = studio.project(project.id)
    opened = stream(studio, project)
    unmarked = (exceptions(studio, project), exported(project)["examples.jsonl"].read_text())
    typed = landed(edit(studio, project, of_family(opened, fifth.family), "e1", answer="A typed ruling."))
    landed_on = exceptions(studio, project)
    undone = landed(post(studio, project, "undo", {"id": "s1"}))
    studio.close()
    again = opening()

    assert (opened, marked[0]) == (was, (0, []))
    # In the pool of the build before, the landing's "out" reads as a leave-out of the expert's.
    assert unmarked == ((1, [("No reason given", [f"claim:{second.id}/a"])]), marked[1])
    assert len(marked[1].splitlines()) == 11
    assert (typed.receipt.seq, landed_on, undone.receipt.seq) == (6, (0, []), 7)
    back = of_family(undone.stream, second.family)
    assert (back.id, back.state, of_family(undone.stream, fifth.family).example.answer) == (second.id, "kept", "A typed ruling.")
    assert (stream(again, again.project(project.id)), exceptions(again, again.project(project.id))) == (undone.stream, (0, []))


def test_an_undo_gives_back_no_keep_that_the_expert_reversed_since(opening):
    """The old text and the model's text each came back by an edit, and between the two the expert left the old one out."""
    studio = opening()
    project = new_set(studio)
    first = at_slot(stream(studio, project), 2)
    judges(studio, project, Judgement(item=f"claim:{first.id}/a", decision="in", edits={"area": "west"}),
           Judgement(item=f"case:{first.id}", decision="in"))
    say(studio, project, "r", "rewrite: alpha", first.id)
    model = of_family(settle(studio, project), first.family)
    keep(studio, project, model)
    old_again = of_family(landed(edit(studio, project, model, "e1", answer=first.example.answer)).stream, first.family)
    judges(studio, project, Judgement(item=f"claim:{first.id}/a", decision="out", text="wrong after all", revises=4))
    left = of_family(stream(studio, project), first.family)
    model_again = of_family(landed(edit(studio, project, left, "e2", answer=model.example.answer)).stream, first.family)
    offered = stream(studio, project).said[0].undo

    undone = of_family(landed(post(studio, project, "undo", {"id": "r"})).stream, first.family)

    assert (old_again.id, left.state, model_again.id, model_again.state, offered) == (first.id, "out", model.id, "kept", True)
    assert (undone.id, undone.state, undone.why, undone.example.answer) == (
        first.id, "out", "You left this example out.", first.example.answer)
    assert said_by_the_log(project) == [(f"claim:{model.id}/a", "out", 6)]
    assert exceptions(studio, project) == (1, [("wrong after all", [f"claim:{first.id}/a"])])


def test_the_keeps_an_instruction_took_back_are_counted_as_they_stand_now(opening):
    studio = opening()
    project = new_set(studio)
    view = stream(studio, project)
    kept = [at_slot(view, n) for n in (1, 2, 4, 5)]
    for row in kept:
        keep(studio, project, row)
    say(studio, project, "all", "every ; append: checked")
    after = settle(studio, project)
    new = [of_family(after, row.family) for row in kept]

    keep(studio, project, new[0])
    leave_out(studio, project, new[1], "dull")
    judged = stream(studio, project)
    landed(edit(studio, project, new[2], "e1", answer="A typed ruling."))
    typed = stream(studio, project)
    say(studio, project, "s2", "rewrite: alpha", new[3].id)
    again = settle(studio, project)

    assert (after.said[0].unkept, [row.changed.was_kept for row in new]) == (4, [True, True, True, True])
    assert (judged.said[0].unkept, [of_family(judged, row.family).changed.was_kept for row in kept]) == (
        2, [False, False, True, True])
    assert (typed.said[0].unkept, of_family(typed, kept[2].family).changed.was_kept) == (1, False)
    # The text of the first instruction is no longer the one that waits, so its line stops counting it.
    last = of_family(again, kept[3].family)
    assert ([(one.id, one.unkept) for one in again.said], last.state, last.changed.by, last.changed.was_kept) == (
        [("all", 0), ("s2", 0)], "check", "s2", False)


def test_a_keep_that_was_taken_back_is_counted_only_while_its_example_waits_for_a_check(opening):
    """A later instruction left the rewritten example out. It is not back in To check, so no line says it is."""
    studio = opening()
    project = new_set(studio)
    second = at_slot(stream(studio, project), 2)
    keep(studio, project, second)
    say(studio, project, "s1", "rewrite: alpha", second.id)
    rewritten = settle(studio, project)
    new = of_family(rewritten, second.family)

    say(studio, project, "all", "every ; drop")
    after = settle(studio, project)

    row = of_family(after, second.family)
    assert (new.state, new.changed.was_kept, rewritten.said[0].unkept) == ("check", True, 1)
    assert (row.id, row.state, row.why) == (new.id, "out", "Your instruction left this example out: “every ; drop”")
    assert ([(one.id, one.unkept) for one in after.said], row.changed.by, row.changed.was_kept) == (
        [("s1", 0), ("all", 0)], "s1", False)
