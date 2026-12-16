"""What the commit route takes from the page once the stream owns the revisions (STREAM.md, invariant G)."""

from __future__ import annotations

from evalminer.studio import store
from evalminer.studio.model import Offer
from tests.studio.conftest import call, new_set, note, run_job
from tests.studio.test_stream import at_slot, folder_of, landed, of_family, post, say, settle, stream, studio_view
from tests.studio.test_stream_kept import keep, leave_out


def test_a_judgement_on_an_earlier_text_of_an_example_is_refused_and_the_live_text_is_judged_as_ever(opening, home):
    studio = opening()
    project = new_set(studio)
    second = at_slot(stream(studio, project), 2)
    leave_out(studio, project, second, "too easy")
    say(studio, project, "s1", "rewrite: alpha", second.id)
    after = settle(studio, project)
    new = of_family(after, second.family)
    commit = f"/p/{project.id}/api/commit"
    restore = {"id": "restore-old", "base": 2,
               "judgements": [{"item": f"claim:{second.id}/a", "decision": "in", "revises": 1}]}
    whole = {"id": "restore-case", "base": 2, "judgements": [{"item": f"case:{second.id}", "decision": "in"}]}
    refused = (409, {"say": "This is an earlier text of an example, so it cannot be judged. Open the example under "
                            "Examples to judge the text it has now."})

    assert (new.id == second.id, new.state, project.view().project.examples) == (False, "check", 11)
    assert [call(studio, "POST", commit, change)[:2] for change in (restore, whole)] == [refused, refused]
    assert (project.workbench.seq, project.view().project.examples, stream(studio, project)) == (2, 11, after)
    # A change the log holds is answered with its receipt, as before.
    assert call(studio, "POST", commit, project.workbench.history()[0].change)[1]["seq"] == 1
    keep_new = {"id": "keep-new", "base": 2, "judgements": [{"item": f"claim:{new.id}/a", "decision": "in"}]}
    assert (call(studio, "POST", commit, keep_new)[0], of_family(stream(studio, project), second.family).state) == (200, "kept")


def test_a_change_from_the_page_cannot_carry_the_id_of_a_landing(opening):
    studio = opening()
    project = new_set(studio)
    second = at_slot(stream(studio, project), 2)
    keep(studio, project, second)
    commit = f"/p/{project.id}/api/commit"
    manual = {"id": "land-manual", "base": 1,
              "judgements": [{"item": f"claim:{second.id}/a", "decision": "out", "revises": 1}]}

    assert call(studio, "POST", commit, manual)[:2] == (409, {
        "say": "The app could not tell this change from one of its own, so it was not saved. Make it again."})
    assert (project.workbench.seq, of_family(stream(studio, project), second.family).state) == (1, "kept")
    assert call(studio, "POST", commit, {**manual, "id": "manual"})[0] == 200


def test_a_job_with_the_id_land_makes_a_proposal_and_is_never_taken_for_a_landing(opening, home):
    studio = opening()
    project = new_set(studio)
    note(project, "lesson: difficulty=easy")
    run_job(project, "revise", id="land")
    proposal = project.offer(Offer(job="land")).proposal
    view = studio_view(studio, project)

    landing = landed(post(studio, project, "land"))

    after = studio_view(studio, project)
    assert (proposal.job, len(proposal.change.add_rules), view.proposal == proposal, view.to_land) == ("land", 1, True, 0)
    assert (landing.receipt, after.proposal, after.job.state, after.job.say) == (
        None, None, "cancelled", "Discarded. Nothing was changed.")
    assert (list(project.workbench.policy().rules), project.workbench.seq, store.revisions(folder_of(home, project))) == (
        [], 1, [0])
