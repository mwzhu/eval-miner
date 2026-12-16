"""Invariants C and U of STREAM.md, under random edits, judgements, instructions and undos through the real engine."""

from __future__ import annotations

import random

import pytest

from evalminer.studio import sheet, store
from evalminer.studio.model import StreamView
from evalminer.workbench.pool import load_pool
from tests.studio.conftest import PLAN, call, judge, new_set
from tests.studio.test_stream import edit, folder_of, landed, post, say, settle, stream

STEPS = 28


def facts(view: StreamView) -> dict[str, tuple]:
    """What the expert sees of each family: the row in its place, its text and tags, and whether it is in the set."""
    return {row.family: (row.id, row.example, row.state, row.why) for row in view.rows}


def judged_keys(project) -> set[str]:
    return {j.item for entry in project.workbench.history() for j in entry.change.judgements}


def default(item) -> tuple[str, str]:
    """What the set does with an item nobody judged, and why."""
    return item.mined, item.mined_why


def last_call(project, key: str) -> int | None:
    return next((entry.seq for entry in reversed(project.workbench.history())
                 if any(j.item == key for j in entry.change.judgements)), None)


def is_judged(id: str, judged: set[str]) -> bool:
    return f"case:{id}" in judged or f"claim:{id}/a" in judged


def moves(before: dict[str, tuple], after: dict[str, tuple], judged: set[str]) -> dict[str, tuple]:
    """What one landing did, as the test saw it: family -> (the row before, the row after, the row before left the set's
    history). A row nobody judged leaves it. A judged row stays, hidden."""
    return {family: (was[0] if was else None, now[0] if now else None, was is not None and not is_judged(was[0], judged))
            for family in {*before, *after} for was, now in [(before.get(family), after.get(family))] if was != now}


def to_take_back(made: dict[str, tuple], now: dict[str, tuple], judged: set[str], held: set[str]) -> set[str]:
    """The families an undo of that landing must move, from STREAM.md and not from the code under test.

    The row the landing made is still the one shown. An example it added or left out goes back only while nobody
    judged it. A row that left the history returns only while no other row holds its id.
    """
    eligible = set()
    for family, (old, new, left) in made.items():
        if new is None or family not in now or now[family][0] != new:
            continue
        if old is None or old == new:
            if not is_judged(new, judged):
                eligible.add(family)
        elif not (left and old in held):
            eligible.add(family)
    return eligible


@pytest.mark.parametrize("seed", range(5))
def test_no_landing_touches_a_judged_item_and_an_undo_puts_back_what_its_landing_changed(opening, home, seed):
    """C: after every landing each judged item is in the new pool as it was. U: an undo restores every family it moves.

    Only the default of an answer may move, and only into or out of "replaced": the rows the stream does not show.
    """
    rng = random.Random(seed)
    studio = opening()
    project = new_set(studio)
    folder = folder_of(home, project)
    before_landing: dict[str, dict[str, tuple]] = {}
    made: dict[str, dict[str, tuple]] = {}
    at: dict[str, int] = {}
    said_by_the_expert: dict[str, int] = {}
    texts: dict[str, list[tuple]] = {}
    checked, undone, model_landings = {0}, 0, set()
    taken_back: set[str] = set()

    def landing(by: str, view: StreamView, judged: set[str], n: int) -> None:
        before_landing[by] = facts(view)
        made[by], at[by] = moves(facts(view), facts(stream(studio, project)), judged), n

    for n in range(STEPS):
        view = stream(studio, project)
        judged = judged_keys(project)
        for row in view.rows:
            was = (row.example.title, row.example.input, row.example.answer, row.example.points)
            if was not in texts.setdefault(row.family, []):
                texts[row.family].append(was)
        row = rng.choice(view.rows)
        op = rng.choice(["edit", "edit", "back", "keep", "leave", "tag", "one", "one", "all", "undo", "undo"])

        if op == "edit":
            typed = rng.choice([{"answer": f"Typed ruling {n}."}, {"title": f"Typed title {n}"},
                                {"input": f"Typed question {n}?"}, {"points": [f"It states fact {n}."]}])
            status, _ = edit(studio, project, row, f"e{n}", **typed)
            assert status == 200
            landing(f"edit:e{n}", view, judged, n)
        if op == "back":
            title, text, answer, points = rng.choice(texts[row.family])
            status, _ = edit(studio, project, row, f"e{n}", title=title, input=text, answer=answer, points=list(points))
            assert status == 200
            landing(f"edit:e{n}", view, judged, n)
        if op in ("keep", "leave", "tag"):
            key = f"claim:{row.id}/a"
            more = {"edits": {"area": rng.choice(PLAN.axes[1].values)}} if op == "tag" else {}
            judge(project, key, "out" if op == "leave" else "in", revises=last_call(project, key), **more)
            said_by_the_expert[row.id] = n
        if op == "one":
            words = rng.choice([f"rewrite: ruling {n}", f"append: w{n}", f"retitle: Model title {n}", "why is this one here?"])
            assert say(studio, project, f"s{n}", words, row.id)[0] == 202
            model_landings.add(f"s{n}")
            settle(studio, project)
            landing(f"s{n}", view, judged, n)
        if op == "all":
            words = rng.choice([f"every ; append: all{n}", f"add: 2 about topic {n}",
                                f"every ; drop [only breaks thirds] ; add: 1 about harder rulings {n}"])
            assert say(studio, project, f"s{n}", words)[0] == 202
            model_landings.add(f"s{n}")
            settle(studio, project)
            landing(f"s{n}", view, judged, n)
        if op == "undo":
            offered = [one.id for one in view.said if one.undo] + [
                one.changed.by for one in view.rows if one.changed and one.changed.undo and one.changed.by.startswith("edit:")]
            held = {one.id for one in store.read_revision(folder, store.revisions(folder)[-1]).rows}
            owed = {by: to_take_back(made[by], facts(view), judged, held) for by in made}
            # Undo is offered only where it has something to take back, and on every instruction that has. An edit
            # shows its Undo on the row it made, so an older edit that made the same row shows none.
            due = {by for by in owed if owed[by] and by not in taken_back}
            assert set(offered) <= due
            assert {one.id for one in view.said if one.undo} == {by for by in due if not by.startswith("edit:")}
            if offered:
                by = rng.choice(sorted(offered))
                after = facts(landed(post(studio, project, "undo", {"id": by})).stream)
                moved = {family for family in {*facts(view), *after} if facts(view).get(family) != after.get(family)}
                assert moved == owed[by]
                for family in moved:
                    was, now = before_landing[by].get(family), after.get(family)
                    old = made[by][family][0]
                    if old is not None and said_by_the_expert.get(old, -1) > at[by]:
                        # The expert judged the old text since, and their word stands: only the text comes back.
                        assert (now[0], now[1].model_copy(update={"tags": {}})) == (was[0], was[1].model_copy(update={"tags": {}}))
                    else:
                        assert now == was
                taken_back.add(by)
                undone += 1

        for rev in [rev for rev in store.revisions(folder) if rev not in checked]:
            head = store.read_head(folder, rev)
            old, new = load_pool(folder, head.meta.parent), load_pool(folder, head.fingerprint)
            bare = {"mined": "", "mined_why": ""}
            assert [key for key in sorted(judged)
                    if new.items[key].model_copy(update=bare) != old.items[key].model_copy(update=bare)] == []
            assert [key for key in sorted(judged) if default(new.items[key]) != default(old.items[key])
                    and ("out", "replaced") not in (default(new.items[key]), default(old.items[key]))] == []
            checked.add(rev)
        newest = load_pool(folder, store.read_head(folder, store.revisions(folder)[-1]).fingerprint)
        shown = {row.id for row in stream(studio, project).rows}
        assert {key for key, item in newest.items.items() if default(item) == ("out", "replaced")} == {
            f"claim:{item.episode_id}/a" for item in newest.items.values() if item.episode_id not in shown}
        policy = call(studio, "GET", f"/p/{project.id}/api/policy")[1]
        assert [row["key"] for group in policy["one_offs"] for row in group["rows"]
                if row["key"].split(":", 1)[1].split("/")[0] not in shown] == []

    # The same revision always gives the same pool: the stored one is what its rows and its hidden rows give.
    for rev in sorted(checked):
        stored = store.read_revision(folder, rev)
        spec = sheet.spec_for(project.id, "Rulings for the invented board game Tarn.", stored.meta.plan)
        assert sheet.to_pool(spec, stored.meta.plan, stored.rows, stored.fingerprint, history=stored.meta.history) == load_pool(
            folder, stored.fingerprint)
    heads = [store.read_head(folder, rev) for rev in sorted(checked)]
    made = {head.pending.change.id: {one.by for one in head.meta.landed} for head in heads if head.pending is not None}
    kept_by_a_model = [j.item for entry in project.workbench.history() for j in entry.change.judgements
                       if j.decision == "in" and made.get(entry.change.id, {"the expert"}) <= model_landings]
    last = stream(studio, project)
    studio.close()
    again = opening()
    assert (kept_by_a_model, stream(again, again.project(project.id))) == ([], last)
    assert len(checked) > 12 and undone > 2
