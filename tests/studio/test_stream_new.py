"""New examples (STREAM.md, "After the first use"): the expert asks for a number of new examples, and code carries
it out. No example the set has is shown to the model for a change, and none moves."""

from __future__ import annotations

import json

import pytest

from evalminer.studio.model import MAX_GROWN, StreamView
from tests.studio.conftest import fake, fake_edited, fake_that_fails, judge, new_set
from tests.studio.test_stream import at_slot, edit, landed, post, records, settle, stream
from tests.studio.test_stream_said import asked, states


def grow(studio, project, id: str, count: object, text: str = "", **more: object) -> tuple[int, dict]:
    return post(studio, project, "say", {"id": id, "text": text, "scope": "new", "count": count, **more})


def as_shown(view: StreamView, upto: int) -> list[tuple]:
    return [(row.id, row.state, row.example, row.changed) for row in view.rows[:upto]]


def test_new_examples_are_written_as_asked_and_no_example_of_the_set_is_put_to_the_model_for_a_change_or_moved(opening, home, tmp_path):
    log = tmp_path / "calls.jsonl"
    studio = opening(fake(log=log))
    project = new_set(studio)
    third = at_slot(stream(studio, project), 3)
    judge(project, f"claim:{third.id}/a", "in")
    before = stream(studio, project)
    wrote_before = len(asked(log, "studio.write"))

    status, body = grow(studio, project, "n1", 3, "harder rulings")
    sent = StreamView.model_validate(body)
    again = grow(studio, project, "n1", 3, "harder rulings")
    after = settle(studio, project)

    one, added = after.said[0], after.rows[len(before.rows):]
    assert (status, again[0], states(sent)) == (202, 202, [("n1", "running")])
    assert (sent.said[0].scope, sent.said[0].count, sent.said[0].text, sent.said[0].target, sent.said[0].family) == (
        "new", 3, "harder rulings", None, None)
    assert (one.state, one.count, one.changed, one.added, one.dropped, one.skipped, one.undo) == ("landed", 3, 0, 3, 0, 0, True)
    assert as_shown(after, len(before.rows)) == as_shown(before, len(before.rows))
    assert [(row.changed.by, row.changed.how, row.changed.before, row.changed.say) for row in added] == [
        ("n1", "added", None, "harder rulings")] * 3
    # The model is asked to write, and never to decide what happens to the set or to change one of its examples.
    # The write ask still shows it judged examples, as every write ask does, so that it knows what the expert keeps.
    writes = asked(log, "studio.write")[wrote_before:]
    assert (len(asked(log, "studio.route")), len(asked(log, "studio.instruct")), len(writes)) == (0, 0, 1)
    assert ("=== INSTRUCTION\nharder rulings\n" in writes[0]["prompt"], "=== ABOUT" in writes[0]["prompt"],
            writes[0]["prompt"].count("=== SLOT ")) == (True, False, 3)
    assert records(home, project) == ["n1"]


def test_new_examples_with_no_words_follow_the_plan_alone_and_their_undo_takes_them_back(opening, home, tmp_path):
    log = tmp_path / "calls.jsonl"
    studio = opening(fake(log=log))
    project = new_set(studio)
    before = stream(studio, project)
    wrote_before = len(asked(log, "studio.write"))

    assert grow(studio, project, "n1", 2)[0] == 202
    after = settle(studio, project)
    undone = landed(post(studio, project, "undo", {"id": "n1"}))

    added = after.rows[len(before.rows):]
    write = asked(log, "studio.write")[wrote_before]["prompt"]
    assert (after.said[0].state, after.said[0].text, after.said[0].added, [row.changed.say for row in added]) == (
        "landed", "", 2, ["", ""])
    assert ("=== INSTRUCTION" in write, write.count("=== SLOT ")) == (False, 2)
    assert ([(one.state, one.undo) for one in undone.stream.said], as_shown(undone.stream, 99)) == (
        [("undone", False)], as_shown(before, 99))


def test_fewer_new_examples_than_asked_are_said_in_a_sentence_and_the_ones_left_out_are_counted(opening, home, tmp_path):
    """The model writes eight examples in one answer. Here its answer for the ninth and tenth never comes, and the
    fake model's seventh example holds `[wrong]`, which the answer check leaves out."""
    down = 'request["purpose"] == "studio.write" and "fewer" in request["prompt"] and "=== SLOT 9" in request["prompt"]'
    studio = opening(fake_that_fails(tmp_path, down))
    project = new_set(studio)
    before = stream(studio, project)

    grow(studio, project, "n1", 3, "plain ones")
    plain = settle(studio, project)
    grow(studio, project, "n2", 10, "fewer of them")
    after = settle(studio, project)

    first, second = plain.said[0], next(one for one in after.said if one.id == "n2")
    new = after.rows[len(before.rows) + 3:]
    assert (first.state, first.added, first.left_out, first.say) == ("landed", 3, 0, "")
    assert (second.state, second.added, second.left_out, [row.state for row in new].count("out"), second.say) == (
        "landed", 8, 1, 1, "The model wrote 8 of the 10 examples you asked for.")


def test_new_examples_the_model_never_wrote_end_as_a_failure_that_says_so_and_the_set_stays(opening, home, tmp_path):
    down = 'request["purpose"] == "studio.write" and "none of them" in request["prompt"]'
    studio = opening(fake_that_fails(tmp_path, down))
    project = new_set(studio)
    before = stream(studio, project)

    grow(studio, project, "n1", 3, "none of them")
    after = settle(studio, project)

    one = after.said[0]
    assert (one.state, one.added, one.undo, one.say) == (
        "failed", 0, False, "The model command failed with “the model is down”, so nothing was changed. Say it again.")
    assert (as_shown(after, 99), records(home, project)) == (as_shown(before, 99), [])


def test_new_examples_whose_check_got_no_answer_land_and_the_lost_answer_is_counted(opening, home, tmp_path):
    """The search for repeated facts is one ask after the examples are written. Here it never answers."""
    studio = opening(fake_that_fails(tmp_path, 'request["purpose"] == "studio.same"'))
    project = new_set(studio)

    grow(studio, project, "n1", 3, "plain ones")
    one = settle(studio, project).said[0]

    assert (one.state, one.added, one.failed, one.say) == ("landed", 3, 1, "")


COPY = """
import os, re
held = json.loads(open({path!r}).read()) if os.path.exists({path!r}) else {{"name": None}}
if request["purpose"] == "studio.write" and "a copy" in request["prompt"]:
    reply["examples"][0].update(input=held["input"], answer=held["answer"], points=held["points"])
if request["purpose"] == "studio.verify" and held.get("dropped") and held["input"] in request["prompt"]:
    raise SystemExit("a copy that is no new example was put to the answer check")
shown = re.findall(r"^=== EXAMPLE (\\S+)", request["prompt"], re.M)
if request["purpose"] == "studio.same" and held["name"] in shown and len(shown) > 1:
    twin = next(name for name in shown if name != held["name"])
    reply["groups"] = [{{"fact": "Both ask for the same ruling.", "examples": [held["name"], twin]}}]
"""


def test_a_new_example_that_repeats_a_text_the_set_once_had_is_not_added_and_the_line_says_one_is_missing(opening, home, tmp_path):
    """The model writes, letter for letter, the text an example had before the expert typed over it. An example is
    named by its text and the set still knows the old one, so no landing can add it. The write ask itself refuses a
    question that an example of the set has now, so only a text from before can come this far. The copy is dropped
    before every check. The fake model here calls the copy and the next new example one fact whenever it is shown
    both, and the next one must not be left out as the repeat of an example that is not added. It also fails the
    answer check of the copy, and no model call may fail."""
    held = tmp_path / "held.json"
    studio = opening(fake_edited(tmp_path, COPY.format(path=str(held))))
    project = new_set(studio)
    first = stream(studio, project).rows[0]
    was = first.example
    held.write_text(json.dumps({"name": first.family, "input": was.input, "answer": was.answer, "points": list(was.points),
                                "dropped": True}))
    landed(edit(studio, project, first, "e1", input="When may a player trade a lantern for two oars at the ferry?"))
    before = stream(studio, project)

    grow(studio, project, "n1", 3, "a copy among them")
    three = settle(studio, project)
    grow(studio, project, "n2", 1, "a copy alone")
    after = settle(studio, project)

    first_ask, second_ask = three.said[0], next(one for one in after.said if one.id == "n2")
    assert (first_ask.state, first_ask.added, first_ask.left_out, first_ask.failed, first_ask.say) == (
        "landed", 2, 0, 0, "The model wrote 2 of the 3 examples you asked for.")
    assert (second_ask.state, second_ask.added, second_ask.undo, second_ask.failed, second_ask.say) == (
        "answered", 0, False, 0, "The model did not write the example you asked for.")
    assert as_shown(after, len(before.rows)) == as_shown(before, len(before.rows))


def test_a_copy_of_a_text_an_undo_hid_is_no_new_example_and_a_copy_of_one_an_undo_took_out_is(opening, home, tmp_path):
    """The undo of an edit keeps the typed text in the set, hidden, under the family of its example. A copy of that
    text bears a name the set knows, so no landing adds it. The undo of an addition takes the example out whole.
    Its family is then live nowhere, though the hidden text still names it, so the same text is a new example again:
    it is counted and it is added."""
    held = tmp_path / "held.json"
    studio = opening(fake_edited(tmp_path, COPY.format(path=str(held))))
    project = new_set(studio)
    before = stream(studio, project)
    grow(studio, project, "n1", 1)
    added = settle(studio, project).rows[len(before.rows)]
    landed(edit(studio, project, added, "e1", input="When may a player trade a lantern for two oars at the ferry?"))
    typed = stream(studio, project).rows[len(before.rows)]
    landed(post(studio, project, "undo", {"id": "edit:e1"}))

    def copy_of(row, id: str, dropped: bool):
        held.write_text(json.dumps({"name": row.id, "input": row.example.input, "answer": row.example.answer,
                                    "points": list(row.example.points), "dropped": dropped}))
        grow(studio, project, id, 1, "a copy alone")
        view = settle(studio, project)
        return view, next(one for one in view.said if one.id == id)

    with_hidden, hidden = copy_of(typed, "n2", dropped=True)
    landed(post(studio, project, "undo", {"id": "n1"}))
    after, taken_out = copy_of(added, "n3", dropped=False)

    assert (typed.id != added.id, typed.family) == (True, added.family)
    assert (hidden.state, hidden.added, hidden.failed, hidden.say, len(with_hidden.rows)) == (
        "answered", 0, 0, "The model did not write the example you asked for.", len(before.rows) + 1)
    assert (taken_out.state, taken_out.added, taken_out.say, [row.id for row in after.rows[len(before.rows):]]) == (
        "landed", 1, "", [added.id])


@pytest.mark.parametrize("body, told", [
    ({"scope": "new", "text": ""}, "say how many"),
    ({"scope": "new", "text": "", "count": True}, "valid integer"),
    ({"scope": "new", "text": "", "count": "2"}, "valid integer"),
    ({"scope": "new", "text": "", "count": 2.0}, "valid integer"),
    ({"scope": "new", "text": "", "count": 0}, "say how many"),
    ({"scope": "new", "text": "", "count": MAX_GROWN + 1}, "say how many"),
    ({"scope": "new", "text": "", "count": 2, "target": "x-000000000000"}, "names no example"),
    ({"scope": "all", "text": "add: 2 about more", "count": 2}, "only for new examples"),
    ({"scope": "all", "text": ""}, "needs its words"),
    ({"scope": "one", "text": "", "target": "x-000000000000"}, "needs its words"),
])
def test_an_instruction_whose_parts_do_not_fit_its_scope_is_refused_with_a_sentence_and_not_stored(opening, home, body, told):
    studio = opening()
    project = new_set(studio)

    status, answer = post(studio, project, "say", {"id": "bad", **body})

    assert (status, told in answer["say"], stream(studio, project).said) == (422, True, ())


def test_the_most_new_examples_one_instruction_may_ask_for_is_taken(opening, home):
    studio = opening()
    project = new_set(studio)

    before = len(stream(studio, project).rows)

    status, body = grow(studio, project, "n1", MAX_GROWN)
    one = settle(studio, project).said[0]

    assert (status, StreamView.model_validate(body).said[0].count) == (202, MAX_GROWN)
    assert (one.state, one.added, len(stream(studio, project).rows) - before) == ("landed", MAX_GROWN, MAX_GROWN)
