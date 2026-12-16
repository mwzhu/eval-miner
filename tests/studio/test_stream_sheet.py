"""The pure landing functions of the stream (STREAM.md): what a landing changes, tells the engine, and what an undo restores."""

from __future__ import annotations

from datetime import UTC, datetime

from evalminer.studio import sheet
from evalminer.studio.model import Lesson, NoteRef, Pref
from evalminer.workbench.model import Rule, Term
from tests.studio.conftest import PLAN

AT = datetime(2026, 1, 1, tzinfo=UTC)
POOL = "f" * 64


def row(name: str, family: str | None = None, **more: object) -> sheet.Example:
    return sheet.Example(**{"id": name, "title": f"Title {name}", "input": f"Question {name}?", "answer": f"Answer {name}.",
                            "origin": "generated", "born": 0, "family": family or name, "at": AT, **more})


def after(old: sheet.Example, name: str, **more: object) -> sheet.Example:
    """A row that takes the place of `old`."""
    return row(name, family=old.family, replaces=old.id, **more)


def said(change) -> list[tuple[str, str, int | None]]:
    return [(j.item, j.decision, j.revises) for j in change.judgements]


def shown(rows, history) -> list[str]:
    return [one.id for one in sheet.live(rows, history).values()]


def test_a_landing_judges_in_only_the_text_the_expert_typed():
    """Invariant T."""
    a, b = row("a"), row("b")
    judged = {"claim:b/a": (3, "in", {})}
    typed = sheet.Result(by="edit:e1", typed=True, family="a", rows=(after(a, "a2", origin="edited"),))
    model = sheet.Result(by="s1", family="b", rows=(after(b, "b2", origin="rewritten"),))

    rows, history, landed = sheet.land([a, b], (), judged, [typed, model])
    change = sheet.landing_change(7, POOL, landed, judged)

    assert ([one.id for one in rows], history) == (["a2", "b", "b2"], ("b",))
    assert (change.base, change.rebase) == (7, POOL)
    assert said(change) == [("case:a2", "in", None), ("claim:a2/a", "in", None), ("claim:b/a", "out", 3)]
    assert said(sheet.landing_change(7, POOL, landed[1:], judged)) == [("claim:b/a", "out", 3)]


def test_a_model_changes_only_what_the_instruction_covers_and_never_drops_a_judged_example():
    """Invariant A."""
    a, b, c, d, e = (row(name) for name in "abcde")
    judged = {"claim:b/a": (2, "in", {}), "claim:d/a": (4, "out", {}), "case:e": (5, "in", {})}
    one = sheet.Result(by="one", family="a", rows=(after(a, "a2"), after(b, "b2")))
    some = sheet.Result(by="some", rows=(after(c, "c2"), row("n")), dropped=("c",))
    every = sheet.Result(by="every", every=True, text="drop the dull ones", rows=(after(b, "b3"),), dropped=("c", "d", "e"))

    rows, history, landed = sheet.land([a, b, c, d, e], (), judged, [one, some, every])

    assert [(r.id, r.status) for r in rows] == [
        ("a2", "in"), ("b", "in"), ("b3", "in"), ("c", "out"), ("d", "in"), ("e", "in"), ("n", "in")]
    assert (history, shown(rows, history)) == (("b",), ["a2", "b3", "c", "d", "e", "n"])
    assert [[(swap.family, swap.how, swap.old, swap.new) for swap in record.swaps] for record in landed] == [
        [("a", "rewritten", "a", "a2")],
        [("n", "added", None, "n")],
        [("b", "rewritten", "b", "b3"), ("c", "dropped", "c", "c")],
    ]
    assert landed[2].swaps[0].unkept == "claim:b/a"
    dropped = rows[3]
    assert (dropped.why, dropped.detail) == (
        "left out by an instruction", "Your instruction left this example out: “drop the dull ones”")
    assert said(sheet.landing_change(9, POOL, landed, judged)) == [("claim:b/a", "out", 2)]


def test_a_result_about_one_example_changes_nothing_outside_its_family_whatever_it_carries():
    """Invariant A: `every` and a drop belong to a result for the whole set."""
    a, b, c = (row(name) for name in "abc")
    one = sheet.Result(by="one", family="a", every=True, text="drop it",
                       rows=(after(a, "a2"), after(b, "b2"), row("n")), dropped=("c", "b"))

    rows, history, landed = sheet.land([a, b, c], (), {}, [one])

    assert ([(r.id, r.status) for r in rows], history) == ([("a2", "in"), ("b", "in"), ("c", "in")], ())
    assert [[(swap.family, swap.how) for swap in record.swaps] for record in landed] == [[("a", "rewritten")]]


def defaults(pool) -> dict[str, tuple[str, str]]:
    """What the set does with each answer nobody judged, and why."""
    return {key: (item.mined, item.mined_why) for key, item in pool.items.items() if item.kind == "claim"}


def test_the_answer_of_a_row_that_is_not_live_is_left_out_as_replaced_and_is_the_same_in_every_other_field():
    a, b = row("a"), row("b", status="out", why="near-duplicate")
    rows = [a, after(a, "a2"), b]
    spec = sheet.spec_for("tarn", "Rulings.", PLAN)

    # With no history a rewrite follows the row it replaced, as in a revision from before the stream.
    first = sheet.to_pool(spec, PLAN, rows, POOL)
    second = sheet.to_pool(spec, PLAN, rows, POOL, history=("a2",))

    assert defaults(first) == {"claim:a/a": ("out", "replaced"), "claim:a2/a": ("in", ""), "claim:b/a": ("out", "near-duplicate")}
    assert defaults(second) == {"claim:a/a": ("in", ""), "claim:a2/a": ("out", "replaced"), "claim:b/a": ("out", "near-duplicate")}
    bare = {"mined": "", "mined_why": ""}
    assert {key: item.model_copy(update=bare) for key, item in first.items.items()} == {
        key: item.model_copy(update=bare) for key, item in second.items.items()}
    assert (first.funnel, first.facets) == (second.funnel, second.facets)
    assert [(item.mined, item.mined_why) for item in first.items.values() if item.kind == "case"] == [("in", "")] * 3


def test_the_carry_lets_only_the_default_of_a_replaced_row_differ():
    """Invariant C, with the one difference a landing and an undo make to a judged row that stays."""
    a, b = row("a"), row("b")
    a2 = after(a, "a2")
    spec = sheet.spec_for("tarn", "Rulings.", PLAN)
    judged = ["case:a", "claim:a/a", "claim:b/a"]
    before = sheet.to_pool(spec, PLAN, [a, b], POOL)
    landed = sheet.to_pool(spec, PLAN, [a, a2, b], POOL)
    left_out = sheet.to_pool(spec, PLAN, [a, b.model_copy(update={"status": "out", "why": "near-duplicate"})], POOL)
    reworded = sheet.to_pool(spec, PLAN, [a.model_copy(update={"answer": "Another answer."}), a2, b], POOL)
    renamed = sheet.to_pool(spec, PLAN, [a.model_copy(update={"title": "Another title"}), a2, b], POOL)

    assert (sheet.broken_carry(before, landed, judged), sheet.broken_carry(landed, before, judged)) == ([], [])
    assert sheet.broken_carry(before, left_out, judged) == ["claim:b/a"]
    assert sheet.broken_carry(before, reworded, judged) == ["claim:a/a"]
    assert sheet.broken_carry(before, renamed, judged) == ["case:a", "claim:a/a"]
    assert sheet.broken_carry(before, sheet.to_pool(spec, PLAN, [a2, b], POOL), judged) == ["case:a", "claim:a/a"]


def test_a_keep_on_the_example_alone_is_recorded_and_not_judged_out():
    """Its answer is replaced, so the example is out as empty. An "out" on it would read as the expert's leave-out."""
    e = row("e")
    judged = {"case:e": (5, "in", {})}
    model = sheet.Result(by="s1", family="e", rows=(after(e, "e2", origin="rewritten"),))

    rows, history, landed = sheet.land([e], (), judged, [model])
    change = sheet.landing_change(7, POOL, landed, judged)
    back = sheet.take_back(rows, history, judged, landed[0], ())[2]

    assert (history, landed[0].swaps[0].unkept, change.rebase, said(change)) == (("e",), "case:e", POOL, [])
    assert (back.swaps[0].rekept, said(sheet.landing_change(8, POOL, [back], judged))) == (None, [])
    # A landing of the build before judged the example out. Its undo still gives that keep back.
    out = {"case:e": (7, "out", {})}
    assert sheet.take_back(rows, history, out, landed[0], {"case:e"})[2].swaps[0].rekept == "case:e"
    # The expert's own "out" on the old text stands.
    assert sheet.take_back(rows, history, out, landed[0], ())[2].swaps[0].rekept is None


def test_a_result_lands_only_on_the_text_its_author_saw():
    """Invariants O and S, on the landing function."""
    a, b, c = row("a"), row("b"), row("c")
    first = sheet.Result(by="first", family="a", rows=(after(a, "a2"),))
    second = sheet.Result(by="second", family="a", rows=(after(row("a2", family="a"), "a3"),))
    blind = sheet.Result(by="blind", family="a", rows=(after(a, "a4"),))
    whole = sheet.Result(by="whole", every=True, rows=(after(a, "a5"), after(b, "b2"), after(c, "c2")))

    rows, history, landed = sheet.land([a, b, c], (), {}, [first, second, blind, whole], busy={"b"})

    assert ([one.id for one in rows], history) == (["a3", "b", "c2"], ())
    assert [(one.by, len(one.swaps), one.skipped) for one in landed] == [
        ("first", 1, 0), ("second", 1, 0), ("blind", 0, 1), ("whole", 1, 2)]


def test_typed_text_that_another_row_holds_gets_its_own_id_and_an_earlier_text_of_the_family_comes_back():
    a = row("a")
    judged = {"claim:a/a": (1, "in", {})}
    text = ("Question a?", "Answer a.", ())
    base = sheet.example_id(*text)

    assert sheet.edited_id("Title", *text, "a", set()) == base
    renamed = sheet.edited_id("New title", *text, "a", {base})
    assert renamed not in (base, sheet.edited_id("Other title", *text, "a", {base}))

    typed = sheet.edited(a, "Title a", "Question a?", "Typed answer.", (), tags={"area": "north"}, checks=["seasons"],
                         taken={"a"}, born=3, at=AT)
    assert (typed.family, typed.replaces, typed.origin, typed.tags, typed.status) == ("a", "a", "edited", {"area": "north"}, "in")
    assert typed.unanswered == {"seasons": "You edited this example, so the check “seasons” has no answer yet."}
    assert sheet.settle(typed, {"seasons"}).why == "not checked"

    rows, history, landed = sheet.land([a], (), judged, [sheet.Result(by="edit:1", typed=True, family="a", rows=(typed,))])
    again = sheet.edited(typed, "Title a", "Question a?", "Answer a.", (), tags={}, checks=[], taken={"a", typed.id},
                         born=4, at=AT)
    judged |= {"claim:a/a": (2, "out", {}), f"case:{typed.id}": (2, "in", {}), f"claim:{typed.id}/a": (2, "in", {})}
    rows, history, back = sheet.land(rows, history, judged, [sheet.Result(by="edit:2", typed=True, family="a", rows=(again,))])

    assert ([one.id for one in rows], history) == (["a", typed.id], (typed.id,))
    assert [(swap.how, swap.old, swap.new, swap.unkept) for swap in back[0].swaps] == [
        ("restored", typed.id, "a", f"claim:{typed.id}/a")]
    assert said(sheet.landing_change(2, POOL, back, judged)) == [
        (f"claim:{typed.id}/a", "out", 2), ("case:a", "in", None), ("claim:a/a", "in", 2)]


def test_an_undo_puts_back_the_row_the_keep_and_its_tag_corrections():
    """Invariant U, on the landing function."""
    a, b, c = row("a"), row("b"), row("c")
    judged = {"claim:a/a": (1, "in", {"area": "south"})}
    result = sheet.Result(by="s1", every=True, text="tidy", rows=(after(a, "a2"), after(b, "b2"), row("n"), row("m")),
                          dropped=("c",))
    rows, history, landed = sheet.land([a, b, c], (), judged, [result])
    assert ([one.id for one in rows], history) == (["a", "a2", "b2", "c", "n", "m"], ("a",))
    assert landed[0].swaps[0].tags == {"area": "south"}

    judged |= {"claim:a/a": (2, "out", {}), "claim:m/a": (3, "in", {})}
    rows, history, back = sheet.take_back(rows, history, judged, landed[0], {"claim:a/a"})

    assert ([(one.id, one.status) for one in rows], history) == ([("a", "in"), ("b", "in"), ("c", "in"), ("m", "in")], ())
    assert (back.by, back.undoes, back.kept, back.skipped) == ("undo:s1", "s1", 1, 0)
    assert [(swap.family, swap.old, swap.new) for swap in back.swaps] == [
        ("a", "a2", "a"), ("b", "b2", "b"), ("n", "n", None), ("c", "c", "c")]
    change = sheet.landing_change(3, POOL, [back], judged)
    assert [(j.item, j.decision, j.edits, j.revises) for j in change.judgements] == [("claim:a/a", "in", {"area": "south"}, 2)]


def test_an_undo_leaves_what_changed_since_and_a_judged_new_row_goes_out():
    a, b = row("a"), row("b")
    one = sheet.Result(by="s1", every=True, rows=(after(a, "a2"), after(b, "b2")))
    rows, history, landed = sheet.land([a, b], (), {}, [one])
    edit = sheet.Result(by="edit:1", typed=True, family="b", rows=(after(row("b2", family="b"), "b3"),))
    rows, history, _ = sheet.land(rows, history, {}, [edit])
    judged = {"claim:a2/a": (5, "in", {})}

    held = {one.id for one in rows}
    assert [sheet.can_undo(swap, sheet.live(rows, history).get(swap.family), judged, held)
            for swap in landed[0].swaps] == [True, False]
    rows, history, back = sheet.take_back(rows, history, judged, landed[0], ())

    assert ([one.id for one in rows], history, back.skipped) == (["a", "a2", "b3"], ("a2",), 1)
    assert said(sheet.landing_change(5, POOL, [back], judged)) == [("claim:a2/a", "out", 5)]
    assert sheet.take_back(rows, history, judged, landed[0], ())[2].swaps == ()


def test_a_landing_with_nothing_for_the_engine_makes_no_change_on_an_empty_log():
    a = row("a")
    _, _, landed = sheet.land([a], (), {}, [sheet.Result(by="s1", family="a", rows=(after(a, "a2"),))])

    assert sheet.landing_change(0, None, landed, {}) is None
    assert sheet.landing_change(0, POOL, landed, {}).judgements == ()
    assert sheet.landing_change(0, POOL, landed, {}).id == sheet.landing_change(0, POOL, landed, {}).id
    assert sheet.landing_change(0, POOL, landed, {}).id != sheet.landing_change(1, POOL, landed, {}).id


def test_the_live_row_of_a_family_is_its_last_row_that_is_not_hidden():
    old, new, other = row("a"), row("a2", family="a"), row("b")

    assert shown([old, new, other], ()) == ["a2", "b"]
    assert shown([old, new, other], ("a2",)) == ["a", "b"]
    assert shown([old, new, other], ("a", "a2")) == ["b"]


def test_a_new_example_whose_question_is_nearly_another_ones_is_left_out():
    a = row("a")
    twin = row("t").model_copy(update={"input": "Question a?"})

    rows, _, landed = sheet.land([a], (), {}, [sheet.Result(by="s1", rows=(twin, row("n")))])

    assert [(one.id, one.status, one.why) for one in rows] == [("a", "in", ""), ("t", "out", "near-duplicate"), ("n", "in", "")]
    assert [swap.how for swap in landed[0].swaps] == ["added", "added"]


def test_the_brief_tells_the_newest_preferences_that_fit_under_its_ceiling():
    """Invariant K, on the function that builds the brief."""
    prefs = [Pref(id=f"p{n}", say=f"{n} " + "x" * 158) for n in range(9)]
    easy = Rule(id="r-easy", kind="claim", when=(Term(facet="difficulty", values=("easy",)),), effect="out")
    because = NoteRef(seq=1, on_version=0, text="it reads too easy " * 6)
    full = PLAN.model_copy(update={"guidance": "g" * 600, "input_style": "i" * 600, "answer_style": "a" * 550,
                                   "waiting": (Lesson(rule=easy, note=because, born=0),) * 12})

    told = sheet.brief(PLAN, (), prefs)
    tight = sheet.brief(full, (), prefs)

    assert [line.source for line in told if line.source.startswith("pref:")] == [f"pref:p{n}" for n in range(3, 9)]
    assert told[-1].say == "Preference: 8 " + "x" * 158
    assert sheet.plan_problem(full) is None
    assert [line.source for line in tight if line.source.startswith("pref:")] == [f"pref:p{n}" for n in range(5, 9)]
    assert sum(len(line.say) + 1 for line in tight) == 3936
