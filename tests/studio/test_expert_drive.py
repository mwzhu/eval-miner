"""What the first expert run found: growth by several tags, rewrites with their own tags, a project name from the
plan, tags that fit the text, one question per fact, facet names a person would use, and the unread notes."""

from __future__ import annotations

from evalminer.llm import Rejected
from evalminer.studio import asks, sheet
from evalminer.studio.model import NewProject, NoteRef, Offer, Upload
from evalminer.workbench.model import Facet
from tests.studio import fake_model
from tests.studio.conftest import PLAN, answers, call, fake_edited, fake_that_fails, judge, new_set, note, run_job, slot

ONE_POINT = ("question,answer,points\n"
             "What is a ridge?,A row of three hill tiles.,It names three tiles.\n"
             "Who moves first?,The youngest player.,It names the youngest player.\n")


def test_a_derived_facet_has_a_name_a_person_would_use_on_cards_and_in_lesson_sentences(opening):
    project = new_set(opening())
    project.add_file(Upload(role="set", name="more.csv", text=ONE_POINT))
    project.offer(Offer(job=run_job(project, "import", id="file").job.id))
    note(project, "lesson: points=1")
    run_job(project, "revise", id="notes")

    proposal = project.offer(Offer(job="notes")).proposal
    project.workbench.commit(proposal.change)

    labels = {facet.name: facet.label for facet in project.workbench.state().facets["claim"]}
    assert labels == {"difficulty": "difficulty", "area": "area", "origin": "source", "born": "added in version",
                      "answer check": "answer check", "points": "grading points"}
    assert proposal.parts[0].say == ("New lesson: leave out every answer where grading points is 1. 2 examples leave. "
                                     "None of your judgements disagrees.")
    assert [shown.say for shown in project.workbench.policy().rules] == [
        "Leave out every answer where grading points is 1"]


def test_the_view_lists_the_unread_notes_oldest_first_with_the_example_each_is_about(opening):
    studio = opening()
    project = new_set(studio)
    row = answers(project, decision="in")[1]
    judge(project, row.key, "out", "fix: a tarn is a lake tile")
    note(project, "lesson: difficulty=easy")

    view = project.view()
    _, body, _ = call(studio, "GET", f"/p/{project.id}/api/studio")

    assert [(n.seq, n.nth, n.text, n.item, n.title) for n in view.notes] == [
        (1, 0, "fix: a tarn is a lake tile", row.key, row.heading.removeprefix("Answer · ")),
        (2, 0, "lesson: difficulty=easy", None, "")]
    assert (view.notes_unread, [n["text"] for n in body["notes"]]) == (
        2, ["fix: a tarn is a lake tile", "lesson: difficulty=easy"])
    run_job(project, "revise", id="notes")
    proposal = project.offer(Offer(job="notes")).proposal
    project.workbench.commit(proposal.change)
    assert project.view().notes == ()


def test_a_plan_job_names_the_project_when_the_expert_gave_no_name_and_the_address_stays(opening):
    studio = opening()
    unnamed = studio.create(NewProject(sentence="Rulings for the invented board game Tarn."))
    named = studio.create(NewProject(sentence="Rulings for the invented board game Tarn.", name="My Tarn set"))
    assert (unnamed.id, unnamed.name) == ("rulings-for-the-invented-board-game", "Rulings for the invented board game")

    for card in (unnamed, named):
        run_job(studio.project(card.id), "plan", id="plan")

    assert [(card.id, card.name) for card in studio.home().projects] == [
        ("my-tarn-set", "My Tarn set"), ("rulings-for-the-invented-board-game", "Tarn referee rulings")]
    _, body, _ = call(studio, "GET", "/p/rulings-for-the-invented-board-game/api/studio")
    assert (body["project"]["id"], body["project"]["name"]) == ("rulings-for-the-invented-board-game", "Tarn referee rulings")


def test_a_plan_reply_without_a_short_name_is_refused():
    ask = asks.plan_ask("Rulings for the invented board game Tarn.", (), ())

    def said(name: str) -> str:
        try:
            ask.check(asks.PlanReply.model_validate({**fake_model.PLAN, "name": name}))
        except Rejected as error:
            return str(error)
        return "accepted"

    assert [said("Tarn referee rulings"), said(" "), said("A name that goes on " * 4), said("Tarn\nrulings")] == [
        "accepted", "the name is empty", "the name is over 60 characters", "the name must be one line"]


def test_a_note_asks_for_more_examples_by_two_tags_or_by_none_and_the_part_names_the_terms(opening):
    """The answer check left slot 7 of the first set out. It was easy and east, so those two values are one behind."""
    project = new_set(opening())
    note(project, "more: area=north,difficulty=hard 3")
    note(project, "more: 2")
    run_job(project, "revise", id="notes")

    proposal = project.offer(Offer(job="notes")).proposal

    assert [(part.id, part.kind, part.say) for part in proposal.parts] == [
        ("more-1", "new", "3 new examples where difficulty is hard and area is north."),
        ("more-2", "new", "2 new examples, spread over every tag.")]
    assert [example.tags for example in proposal.parts[0].after] == [{"difficulty": "hard", "area": "north"}] * 3
    assert [example.tags for example in proposal.parts[1].after] == [
        {"difficulty": "easy", "area": "east"}, {"difficulty": "medium", "area": "north"}]
    project.workbench.commit(proposal.change)
    new = [row for row in answers(project) if row.facets["born"] == "1"]
    assert sorted((row.facets["difficulty"], row.facets["area"]) for row in new) == [
        ("easy", "east"), ("hard", "north"), ("hard", "north"), ("hard", "north"), ("medium", "north")]


def test_one_version_adds_at_most_forty_examples_from_notes_and_says_what_it_cut(opening):
    project = new_set(opening())
    for _ in range(3):
        note(project, "more: area=north 16")
    note(project, "more: area=south 2")
    run_job(project, "revise", id="notes")

    proposal = project.offer(Offer(job="notes")).proposal

    assert [part.say for part in proposal.parts] == [
        "15 new examples where area is north. 1 more candidate left out by a check.",
        "14 new examples where area is north. 2 more candidates left out by a check.",
        "7 new examples where area is north. Your note asked for 16, and one version adds at most 40 new examples. "
        "1 more candidate left out by a check."]
    assert [(u.note.text, u.why) for u in proposal.unread] == [
        ("more: area=south 2", "The notes before this one already ask for 40 new examples, the most one version adds. "
                               "Ask again after this version.")]


def test_a_request_for_more_examples_is_checked_against_the_tags_of_the_plan():
    notes = (NoteRef(seq=1, on_version=0, text="note 1"),)
    facets = [Facet(name=axis.name, label=axis.name, values=axis.values, editable=True) for axis in PLAN.axes]
    ask = asks.read_ask(notes, {}, {}, PLAN, sheet.brief(PLAN, ()), facets)

    def said(*where: tuple[str, str], count: int = 2) -> str:
        more = {"note": 1, "where": [{"tag": tag, "value": value} for tag, value in where], "count": count}
        reply = asks.ReadReply.model_validate({"fixes": [], "lessons": [], "checks": [], "more": [more], "skipped": []})
        try:
            ask.check(reply)
        except Rejected as error:
            return str(error)
        return "accepted"

    assert said() == "accepted"
    assert said(("area", "north"), ("difficulty", "hard")) == "accepted"
    assert said(("area", "centre")) == "accepted"
    assert said(("colour", "red")) == "'colour' is not a tag. Choose from ['area', 'difficulty']"
    assert said(("area", "north"), ("area", "south")) == "the request of note 1 names the tag area twice"
    assert said(("area", "north"), count=17) == "ask for 1 to 16 examples per note"


def test_a_rewrite_carries_its_own_tags_and_the_proposal_shows_them(opening):
    project = new_set(opening())
    easy = next(row for row in answers(project, decision="in") if slot(row) == 1)
    judge(project, easy.key, "out", "fix: too easy, so ask about the ridge rule [difficulty=hard]")
    run_job(project, "revise", id="notes")

    proposal = project.offer(Offer(job="notes")).proposal
    project.workbench.commit(proposal.change)

    (fix,) = proposal.parts
    assert (fix.before.tags, fix.after[0].tags) == (
        {"difficulty": "easy", "area": "north"}, {"difficulty": "hard", "area": "north"})
    rewritten = next(row for row in answers(project) if row.facets["origin"] == "rewritten")
    assert (rewritten.facets["difficulty"], rewritten.facets["area"], rewritten.outcome.decision) == ("hard", "north", "in")


def test_a_rewrite_reply_must_give_every_tag_one_value_of_the_plan():
    row = sheet.Example(id="x-1", title="A ridge", input="What is a ridge?", answer="Three hill tiles.",
                        tags={"difficulty": "easy", "area": "north"}, origin="generated", born=0, family="x-1",
                        at="2026-01-01T00:00:00Z")
    ask = asks.rewrite_ask(PLAN, sheet.brief(PLAN, ()), row, NoteRef(seq=1, on_version=0, text="too easy"), {})

    def said(*tags: tuple[str, str]) -> str:
        reply = asks.RewriteReply(title="A ridge", input="How long is a ridge?", answer="Three hill tiles.", points=[],
                                  passages=[], tags=[{"tag": tag, "value": value} for tag, value in tags])
        try:
            ask.check(reply)
        except Rejected as error:
            return str(error)
        return "accepted"

    assert said(("difficulty", "hard"), ("area", "north")) == "accepted"
    assert said(("difficulty", "hard")) == "the rewrite needs one value for each of these tags: ['difficulty', 'area']"
    assert said(("difficulty", "legendary"), ("area", "north")) == (
        "choose the value of difficulty for the rewrite from ['easy', 'medium', 'hard']")
    assert said(("difficulty", "hard"), ("area", "north"), ("area", "south")) == "the rewrite names the tag area twice"
    assert said(("difficulty", "hard"), ("area", "north"), ("mood", "calm")) == (
        "'mood' is not a tag. Choose from ['area', 'difficulty']")


MARKS = """if request["purpose"] == "studio.write":
    for one in reply["examples"]:
        one["input"] += {2: " [fits area=west]", 5: " [fits no difficulty]"}.get(one["slot"], "")"""


def test_an_example_whose_text_contradicts_a_tag_takes_the_value_that_fits_or_is_left_out(opening, tmp_path):
    """The fake answer check reads the marks: slot 2 (medium, south) fits west, and no difficulty fits slot 5 (medium)."""
    studio = opening(fake_edited(tmp_path, MARKS))
    project = new_set(studio)

    view = project.view()
    by_slot = {slot(row): row for row in answers(project)}
    moved, unfit = by_slot[2], by_slot[5]
    parts = {}
    for row in (moved, unfit):
        _, card, _ = call(studio, "GET", f"/p/{project.id}/api/card/{row.card}")
        parts[row.key] = next(part for part in card["parts"] if part["key"] == row.key)

    assert (view.job.say, view.job.written, view.job.left_out) == (
        "12 of 12 written. The answer check changed a tag on 1 example.", 10, 2)
    assert (moved.facets["difficulty"], moved.facets["area"], moved.outcome.decision) == ("medium", "west", "in")
    assert parts[moved.key]["view"]["texts"]["tag changed by the answer check"] == (
        "The answer check changed area from south to west. The mark says so.")
    assert (unfit.outcome.decision, unfit.outcome.by) == ("out", "mined")
    assert (parts[unfit.key]["mined"], parts[unfit.key]["can_include"]) == (
        {"decision": "out", "why": "tag does not fit"}, True)
    assert parts[unfit.key]["view"]["texts"]["left out because"] == (
        "The answer check found no value of difficulty that fits this example. It was written as medium. "
        "The mark says so.")
    assert judge(project, unfit.key, "in").diff.cases_in == (10, 11)


def test_the_answer_check_moves_an_example_only_to_a_value_of_the_plan():
    row = sheet.Example(id="x-1", title="A ridge", input="What is a ridge?", answer="Three hill tiles.",
                        tags={"difficulty": "easy", "area": "north"}, origin="generated", born=0, family="x-1",
                        at="2026-01-01T00:00:00Z")
    (ask,) = asks.verify_asks(PLAN, [row], {})

    def said(*misfits: tuple[str, str]) -> str:
        verdict = {"claim": "x-1", "supported": True, "reason": "It reads right.",
                   "misfits": [{"tag": tag, "value": value, "why": "The text says so."} for tag, value in misfits]}
        try:
            ask.check(asks.VerifyReply.model_validate({"checks": [verdict]}))
        except Rejected as error:
            return str(error)
        return "accepted"

    assert [said(), said(("area", "west")), said(("area", ""))] == ["accepted"] * 3
    assert said(("area", "centre")) == (
        "choose the value of area for x-1 from ['north', 'south', 'east', 'west'], or give an empty value when none fits")
    assert said(("mood", "calm")) == "'mood' is not a tag. Choose from ['area', 'difficulty']"
    assert said(("area", "west"), ("area", "east")) == "x-1 names the tag area twice"


FACTS = """if request["purpose"] == "studio.write":
    later = "=== TITLES IN THE SET" in request["prompt"]
    marks = ({1: " [fact a]", 2: " [fact b]", 3: " [fact b]"} if later else
             {1: " [fact a]", 2: " [fact a]", 7: " [fact b]", 9: " [fact b]", 11: " [fact b]"})
    for one in reply["examples"]:
        mark = marks.get(one["slot"], "")
        one["title"] = f"{'Later' if later else 'Tile'}{mark}-{one['slot']}"
        one["input"] += mark"""
"""The first set holds fact a in slots 1 and 2 and fact b in slots 7, 9 and 11. Later examples hold a in 1, b in 2 and 3."""


def card_part(studio, project, row) -> dict:
    _, card, _ = call(studio, "GET", f"/p/{project.id}/api/card/{row.card}")
    return next(part for part in card["parts"] if part["key"] == row.key)


def test_the_first_set_keeps_the_first_example_of_each_fact_and_one_click_keeps_another(opening, tmp_path):
    """Slot 7 holds fact b first, and the answer check leaves it out. So slot 9 is the one that stays for fact b."""
    studio = opening(fake_edited(tmp_path, FACTS))
    project = new_set(studio)

    view = project.view()
    by_slot = {slot(row): row for row in answers(project)}
    second, third = card_part(studio, project, by_slot[2]), card_part(studio, project, by_slot[11])

    assert (view.job.say, view.job.written, view.job.left_out) == (
        "12 of 12 written. 2 examples are left out because another example tests the same fact.", 9, 3)
    assert sorted(n for n, row in by_slot.items() if row.outcome.decision == "out") == [2, 7, 11]
    assert (second["mined"], second["can_include"]) == (
        {"decision": "out", "why": "Tests the same fact as “Tile [fact a]-1”"}, True)
    assert second["view"]["texts"]["left out because"] == (
        "Both hold the mark a. “Tile [fact a]-1” already tests this. Keep this example if the set should test it twice.")
    assert third["mined"] == {"decision": "out", "why": "Tests the same fact as “Tile [fact b]-9”"}
    assert project.workbench.state().funnel == {
        "episodes": 12, "admitted": 9, "rejected": 3, "answer check disagreed": 1, "same fact": 2}
    assert judge(project, by_slot[2].key, "in").diff.cases_in == (9, 10)


def test_a_later_generation_is_compared_with_what_the_set_holds(opening, tmp_path):
    """The set holds fact a (slot 1). It does not hold fact b: slot 9 does, and the expert left that one out."""
    studio = opening(fake_edited(tmp_path, FACTS))
    project = new_set(studio)
    judge(project, {slot(row): row for row in answers(project)}[9].key, "out")

    view = run_job(project, "generate", id="later", count=4)
    proposal = project.offer(Offer(job="later")).proposal
    project.workbench.commit(proposal.change)
    later = {row.heading: row.outcome.decision for row in answers(project) if "Later" in row.heading}

    assert view.job.say == "4 of 4 written. 2 examples are left out because another example tests the same fact."
    assert [part.say for part in proposal.parts] == ["2 new examples. 2 more candidates left out by a check."]
    assert later == {"Answer · Later [fact a]-1": "out", "Answer · Later [fact b]-2": "in",
                     "Answer · Later [fact b]-3": "out", "Answer · Later-4": "in"}
    whys = {row.heading: card_part(studio, project, row)["mined"]["why"] for row in answers(project, decision="out")
            if "Later" in row.heading}
    assert whys == {"Answer · Later [fact a]-1": "Tests the same fact as “Tile [fact a]-1”",
                    "Answer · Later [fact b]-3": "Tests the same fact as “Later [fact b]-2”"}


def test_examples_a_note_asks_for_are_compared_with_what_the_set_holds(opening, tmp_path):
    """The set holds fact a (slot 1) and fact b (slot 9). Of the four new examples only the last holds neither."""
    studio = opening(fake_edited(tmp_path, FACTS))
    project = new_set(studio)
    note(project, "more: 4")

    view = run_job(project, "revise", id="notes")
    proposal = project.offer(Offer(job="notes")).proposal

    assert view.job.say == ("1 note read: 0 rewrites, 0 lessons, 4 new examples, 0 not acted on. "
                            "3 examples are left out because another example tests the same fact.")
    assert [part.say for part in proposal.parts] == [
        "1 new example, spread over every tag. 3 more candidates left out by a check."]


def test_a_failed_search_for_repeated_facts_does_not_fail_the_job_and_the_job_says_so(opening, tmp_path):
    studio = opening(fake_that_fails(tmp_path, 'request["purpose"] == "studio.same"'))
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    project.set_plan(PLAN)

    job = run_job(project, "generate", id="first").job

    assert (job.state, job.written, job.left_out, job.failed_asks) == ("ready", 11, 1, 1)
    assert job.say == ("12 of 12 written. The check for repeated facts failed, so the set may test one fact twice. "
                       "One call to the model failed: command exited 1: the model is down.")


def an_example(n: int) -> sheet.Example:
    return sheet.Example(id=f"x-{n}", title=f"Tile {n}", input=f"What is tile {n}?", answer=f"Tile {n}.",
                         origin="generated", born=0, family=f"x-{n}", at="2026-01-01T00:00:00Z")


def test_the_search_for_repeated_facts_is_bounded_and_its_reply_is_checked():
    rows, held = [an_example(n) for n in range(90)], [an_example(n) for n in range(100, 400)]

    made = asks.same_asks(rows, held)
    first = made[0]

    def said(*groups: tuple[str, ...], fact: str = "Tiles are tiles.") -> str:
        reply = {"groups": [{"fact": fact, "examples": list(group)} for group in groups]}
        try:
            first.check(asks.SameReply.model_validate(reply))
        except Rejected as error:
            return str(error)
        return "accepted"

    assert [ask.prompt.count("=== EXAMPLE ") for ask in made] == [40, 40, 10]
    assert [len(ask.prompt.split("=== OTHER EXAMPLES\n")[1].split("\n=== ")[0].splitlines()) for ask in made] == [200] * 3
    assert asks.same_asks(rows[:1], []) == []
    assert [said(), said(("x-0", "x-1"), ("x-2", "x-399"))] == ["accepted"] * 2
    assert said(("x-0", "x-9000")) == "'x-9000' is not an example id of this request"
    assert said(("x-0", "x-1"), ("x-1", "x-2")) == "x-1 is listed twice. List every example in one group at most"
    assert said(("x-0",)) == "a group needs two example ids or more"
    assert said(("x-398", "x-399")) == "every group needs the id of one EXAMPLE block or more"
    assert said(("x-0", "x-1"), fact="x-0, x-1: tiles are tiles.") == (
        "state the fact of a group in words, without the ids of its examples")


def test_groups_that_share_an_example_are_one_fact_and_only_a_new_example_is_left_out():
    rows = [an_example(1), an_example(2), an_example(3).model_copy(update={"status": "out", "why": "not checked"}),
            an_example(4), an_example(5)]

    after = sheet.repeats(rows, [("Fact one.", ["x-1", "x-2"]), ("Fact two.", ["x-2", "x-3", "x-4"]),
                                 ("Fact three.", ["x-5", "x-9"])], {"x-9": "Held tile"})

    assert [(row.id, row.status, row.why, row.same) for row in after] == [
        ("x-1", "in", "", None),
        ("x-2", "out", "Tests the same fact as “Tile 1”", "x-1"),
        ("x-3", "out", "not checked", None),
        ("x-4", "out", "Tests the same fact as “Tile 1”", "x-1"),
        ("x-5", "out", "Tests the same fact as “Held tile”", "x-9")]
    assert after[3].detail == "Fact two. “Tile 1” already tests this. Keep this example if the set should test it twice."
