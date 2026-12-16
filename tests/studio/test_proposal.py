"""A model revision goes through one engine change. What the page shows is what the engine applies."""

from __future__ import annotations

import hashlib

from evalminer.studio import sheet
from evalminer.studio.model import JobRequest, NewProject, Offer, ProposalView, Proposed, StudioView, Upload
from evalminer.workbench.model import Receipt, Term
from evalminer.workbench.pool import fingerprint
from tests.studio.conftest import PLAN, answers, call, fake, judge, new_set, note, run_job, slot, wait


def test_first_set_opens_as_version_0_with_no_change_to_confirm(opening):
    studio = opening()
    project = new_set(studio)

    view = project.view()
    assert (view.project.stage, view.project.version, view.proposal) == ("open", 0, None)
    assert view.job.state == "used"
    assert (view.job.written, view.job.left_out) == (11, 1)
    assert view.project.examples == 11
    assert project.workbench.history() == []
    left = [row for row in answers(project) if row.outcome.decision == "out"]
    assert [(row.outcome.by, row.facets["answer check"]) for row in left] == [("mined", "disagreed")]


def test_the_shown_diff_is_the_engines_preview_of_the_change_and_the_commit_applies_it(opening):
    studio = opening()
    project = new_set(studio)
    medium = next(row for row in answers(project) if row.facets["difficulty"] == "medium")
    judge(project, medium.key, "out", "fix: a tarn is a lake tile")
    note(project, "lesson: difficulty=easy")
    run_job(project, "revise", id="notes")

    status, body, _ = call(studio, "POST", f"/p/{project.id}/api/studio/proposal", Offer(job="notes"))
    proposal = StudioView.model_validate(body).proposal

    assert status == 200
    assert [(part.kind, part.problem) for part in proposal.parts] == [("fix", ""), ("lesson", "")]
    assert proposal.parts[1].say == ("New lesson: leave out every answer where difficulty is easy. 3 examples leave. "
                                     "None of your judgements disagrees.")
    assert proposal.accepted == tuple(part.id for part in proposal.parts)
    assert proposal.change.rebase == fingerprint(project.workbench._run)
    assert [rule.when for rule in proposal.change.add_rules] == [(Term(facet="difficulty", values=("easy",)),)]
    assert proposal.diff == project.workbench.preview(proposal.change)
    assert (proposal.diff.cases_in, proposal.diff.refused, proposal.diff.orphans) == ((10, 8), None, ())

    status, body, _ = call(studio, "POST", f"/p/{project.id}/api/commit", proposal.change)
    receipt = Receipt.model_validate(body)

    assert status == 200
    assert receipt.diff == proposal.diff
    assert receipt.health.cases_in == 8
    view = project.view()
    assert (view.proposal, view.job.state, view.notes_unread) == (None, "used", 0)
    assert [shown.rule.id for shown in project.workbench.policy().rules] == [r.id for r in proposal.change.add_rules]
    assert answers(project, decision="in", where=[Term(facet="difficulty", values=("easy",))]) == []


def test_the_same_offer_twice_gives_the_same_change(opening):
    project = new_set(opening())
    note(project, "lesson: difficulty=easy")
    run_job(project, "revise", id="notes")

    first = project.offer(Offer(job="notes")).proposal
    second = project.offer(Offer(job="notes")).proposal

    assert second == first
    assert first.change.id.startswith("studio-")


def test_a_judgement_after_the_offer_makes_the_change_stale_and_a_new_offer_fits_it(opening):
    project = new_set(opening())
    note(project, "lesson: difficulty=easy")
    run_job(project, "revise", id="notes")
    stale = project.offer(Offer(job="notes")).proposal
    hard = next(row for row in answers(project) if row.facets["difficulty"] == "hard")
    judge(project, hard.key, "out")

    shown = project.view().proposal
    fresh = project.offer(Offer(job="notes")).proposal

    assert shown.diff.refused.reason == "stale"
    assert (fresh.change.base, fresh.change.rebase) == (stale.change.base + 1, stale.change.rebase)
    assert fresh.diff.refused is None
    assert fresh.diff.cases_in == (10, 7)


def test_an_unticked_part_stays_out_and_an_empty_choice_discards_the_proposal(opening):
    project = new_set(opening())
    medium = next(row for row in answers(project) if row.facets["difficulty"] == "medium")
    judge(project, medium.key, "out", "fix: a tarn is a lake tile")
    note(project, "lesson: difficulty=easy")
    run_job(project, "revise", id="notes")
    both = project.offer(Offer(job="notes")).proposal
    fix, lesson = (part.id for part in both.parts)

    only_fix = project.offer(Offer(job="notes", parts=(fix,))).proposal
    assert only_fix.accepted == (fix,)
    assert only_fix.change.add_rules == ()
    assert only_fix.diff.cases_in == (10, 11)

    gone = project.offer(Offer(job="notes", parts=()))
    assert (gone.proposal, gone.job.state, gone.job.say) == (None, "cancelled", "Discarded. Nothing was changed.")
    assert project.workbench.state().rebase is None
    assert gone.notes_unread == 2
    assert lesson not in {shown.rule.id for shown in project.workbench.policy().rules}


def test_a_lesson_the_experts_own_judgements_contradict_names_the_example_and_says_what_to_do(opening):
    project = new_set(opening())
    breaking = [row for row in answers(project, decision="in")][2]
    judge(project, breaking.key, "in")
    note(project, "check: thirds | Does the question break thirds? | yes")
    run_job(project, "revise", id="notes")

    proposal = project.offer(Offer(job="notes")).proposal

    assert [part.problem for part in proposal.parts] == [
        f"This lesson disagrees with what you decided on “{breaking.heading.removeprefix('Answer · ')}”. "
        "To use it, discard this proposal, judge that again, then propose again."]
    assert (proposal.accepted, proposal.change.add_rules, proposal.diff.refused) == ((), (), None)


def test_with_no_judgement_yet_more_examples_are_installed_at_once(opening):
    project = new_set(opening())

    view = run_job(project, "generate", id="more", count=6)
    after = project.offer(Offer(job="more"))

    assert (view.job.written, view.job.left_out) == (6, 0)
    assert (after.proposal, after.job.state, after.project.version, after.project.examples) == (None, "used", 0, 17)
    assert project.workbench.history() == []


def test_a_job_or_a_plan_change_waits_until_the_proposal_is_applied_or_discarded(opening):
    studio = opening()
    project = new_set(studio)
    note(project, "lesson: difficulty=easy")
    run_job(project, "revise", id="notes")
    project.offer(Offer(job="notes"))
    sentence = {"say": "A proposed version waits for you. Apply it or discard it first."}

    assert call(studio, "POST", f"/p/{project.id}/api/studio/jobs", JobRequest(id="x", kind="generate"))[:2] == (409, sentence)
    assert call(studio, "POST", f"/p/{project.id}/api/studio/plan", PLAN.model_copy(update={"count": 20}))[:2] == (409, sentence)


def test_revise_keeps_every_judged_row_and_drops_a_rewrite_of_an_example_the_expert_kept():
    def row(text: str, **more: object) -> sheet.Example:
        name = sheet.example_id(text, "a", ())
        fields = {"id": name, "title": text, "input": text, "answer": "a", "origin": "generated", "born": 0,
                  "family": name, "at": "2026-01-01T00:00:00Z"} | more
        return sheet.Example(**fields)

    kept, left, free = row("kept one two three"), row("left four five six"), row("free seven eight nine")
    new_kept = row("kept rewritten ten eleven", replaces=kept.id, family=kept.id, origin="rewritten", born=1)
    new_left = row("left rewritten twelve thirteen", replaces=left.id, family=left.id, origin="rewritten", born=1)
    new_free = row("free rewritten fourteen fifteen", replaces=free.id, family=free.id, origin="rewritten", born=1)
    parts = tuple(Proposed(id=f"fix-{old.id}", kind="fix", say="", before=sheet.view(old), after=(sheet.view(new),))
                  for old, new in ((kept, new_kept), (left, new_left), (free, new_free)))
    draft = sheet.Draft(job="j", kind="revise", read_through=3, plan=PLAN, rows=(new_kept, new_left, new_free), parts=parts)

    rows = sheet.revise((kept, left, free), {kept.id: "in", left.id: "out"}, draft, {part.id for part in parts})

    assert [r.title for r in rows] == ["kept one two three", "left four five six", "left rewritten twelve thirteen",
                                       "free rewritten fourteen fifteen"]
    assert rows[:2] == (kept, left)


def test_every_judgement_holds_after_a_revision_and_one_made_while_the_job_ran_wins(opening, tmp_path):
    studio = opening(fake(sleep=250))
    project = new_set(studio)
    rows = answers(project, decision="in")
    fixed, flipped, kept, dropped, retagged, late = (rows[n].key for n in (0, 1, 2, 4, 5, 7))
    judge(project, fixed, "out", "fix: the ruling is the other way round")
    judge(project, flipped, "out", "fix: this one names the wrong tile")
    judge(project, kept, "in")
    judge(project, dropped, "out")
    judge(project, retagged, "in", edits={"difficulty": "medium"})
    note(project, "more: area=north 2")
    before = {key: project.workbench.card(key) for key in (fixed, flipped, kept, dropped, retagged, late)}

    project.start(JobRequest(id="notes", kind="revise"))
    assert project.view().job.state == "running"
    took_back = judge(project, flipped, "in", revises=2)
    judge(project, late, "out", "not a real rule")
    view = wait(project)
    assert view.job.state == "ready", view.job.say
    proposal = project.offer(Offer(job="notes")).proposal
    receipt = project.workbench.commit(proposal.change)

    assert took_back.seq == 7
    assert (proposal.diff.orphans, proposal.diff.edits_dropped, receipt.diff.refused) == ((), (), None)
    rewrites = [part for part in proposal.parts if part.kind == "fix"]
    assert [part.before.key for part in rewrites] == [sheet.case_key(sheet.example_of(key)) for key in (fixed, flipped)]
    now = {row.key: row for row in answers(project)}
    assert sheet.answer_key(sheet.example_of(rewrites[0].after[0].key)) in now
    assert sheet.answer_key(sheet.example_of(rewrites[1].after[0].key)) not in now
    expected = {fixed: ("out", {}), flipped: ("in", {}), kept: ("in", {}), dropped: ("out", {}),
                retagged: ("in", {"difficulty": "medium"}), late: ("out", {})}
    for key, (decision, edits) in expected.items():
        card = project.workbench.card(key)
        part = next(p for p in card.parts if p.key == key)
        was = next(p for p in before[key].parts if p.key == key)
        assert (part.outcome.decision, part.outcome.edits, part.outcome.by) == (decision, edits, "judgement"), key
        assert (card.input, part.view) == (before[key].input, was.view), key


def test_the_proposal_view_validates_and_names_its_change_by_content(opening):
    project = new_set(opening())
    note(project, "lesson: difficulty=easy")
    run_job(project, "revise", id="notes")

    proposal = project.offer(Offer(job="notes")).proposal

    assert ProposalView.model_validate(proposal.model_dump(mode="json")) == proposal
    rule = proposal.change.add_rules[0]
    body = f'["{proposal.change.rebase}", 1, ["{rule.id}"]]'
    assert proposal.change.id == "studio-" + hashlib.sha256(body.encode()).hexdigest()[:16]


def test_a_draft_made_before_a_check_changed_is_refused_and_no_recorded_answer_flips(opening):
    """Draft `b` asks the question of the check `thirds` the other way round, and is made before draft `a` is applied."""
    studio = opening()
    project = new_set(studio)
    breaker = next(row for row in answers(project, decision="in") if slot(row) % 3 == 0)
    judge(project, breaker.key, "out", "check: thirds | Does the question break thirds? | yes")
    run_job(project, "revise", id="a")
    judge(project, breaker.key, "out", "check: thirds | Does the question keep to thirds? | no ; more: area=north 3",
          revises=1)
    run_job(project, "revise", id="b")
    first = project.offer(Offer(job="a")).proposal
    receipt = project.workbench.commit(first.change)
    yes = [Term(facet="thirds", values=("yes",))]
    recorded = {row.key: (row.facets["thirds"], row.outcome.decision) for row in answers(project)}
    assert (receipt.diff.cases_in, sorted(slot(row) for row in answers(project, where=yes))) == ((10, 7), [3, 6, 9, 12])

    status, body, _ = call(studio, "POST", f"/p/{project.id}/api/studio/proposal", Offer(job="b", parts=("more-1",)))

    assert (status, body) == (409, {"say": "The check “thirds” changed after this draft was made, so its answers no "
                                           "longer fit. Start a new job."})
    view = project.view()
    assert (view.proposal, view.project.examples) == (None, 7)
    assert [(check.question, check.bad) for check in view.plan.checks] == [("Does the question break thirds?", "yes")]
    assert {row.key: (row.facets["thirds"], row.outcome.decision) for row in answers(project)} == recorded


def test_a_file_whose_rows_were_turned_down_is_still_there_to_import(opening):
    text = "question,answer\nWhat is a ridge?,A row of three hill tiles.\nWho moves first?,The youngest player.\n"
    studio = opening()
    project = new_set(studio)
    judge(project, answers(project, decision="in")[0].key, "in")
    project.add_file(Upload(role="set", name="more.csv", text=text))
    run_job(project, "generate", id="more", count=3)
    proposal = project.offer(Offer(job="more", parts=("write",))).proposal
    project.workbench.commit(proposal.change)
    fresh = studio.project(studio.create(NewProject(sentence="A second Tarn set.")).id)
    fresh.set_plan(PLAN)
    fresh.add_file(Upload(role="set", name="more.csv", text=text))
    run_job(fresh, "generate", id="first")
    fresh.offer(Offer(job="first", parts=("write",)))

    assert ([part.id for part in proposal.parts], proposal.accepted) == (["import", "write"], ("write",))
    for one, examples in ((project, 14), (fresh, 11)):
        assert one.view().project.examples == examples
        status, _, _ = call(studio, "POST", f"/p/{one.id}/api/studio/jobs", JobRequest(id="imp", kind="import"))
        assert (status, wait(one).job.say) == (202, "2 examples read from your file.")
