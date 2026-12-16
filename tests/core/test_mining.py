from pathlib import Path

import pytest

from evalminer.cases import Dropped, Finding, FindingsReply
from evalminer.labelling import NO_BACKING, NO_FIX, bind_findings, hunk_tail, pre_ask_drop
from evalminer.mining import apply_actors, build_case, drafts, rounds
from evalminer.spec import WorkflowSpec, load_spec
from evalminer.timeline import Actor
from tests.core.helpers import BOT, OLIVIA, PAT, episode, event, findings_spec, good_reply, state

SPEC = WorkflowSpec.model_validate(findings_spec(Path("unused.jsonl")))
SPECS_DIR = Path(__file__).parents[2] / "specs"


def finding(id: str, cites: tuple[str, ...], severity: str, corrected_by: str | None) -> Finding:
    return Finding(
        id=id,
        cites=cites,
        title="t",
        statement="s",
        severity=severity,
        category="correctness",
        quote="q",
        corrected_by=corrected_by,
        backing="corrected" if corrected_by else "person",
    )


def test_owner_thread_is_admitted_only_when_a_later_change_corrected_it():
    ep = episode("ep2", [event("o1", 2, OLIVIA, thread="t-own")])
    made, dropped = drafts(ep, SPEC)
    assert [(d.id, d.raised_on, d.candidates) for d in made] == [("t-own", "s0", ("s2",))]
    assert dropped == ()

    corrected = bind_findings(FindingsReply.model_validate(good_reply(["t-own"], corrected_by="s2")), made, ep, SPEC)
    assert [(c.backing, c.corrected_by) for c in corrected.claims] == [("corrected", "s2")]
    assert corrected.dropped == ()

    uncorrected = bind_findings(FindingsReply.model_validate(good_reply(["t-own"])), made, ep, SPEC)
    assert uncorrected.claims == ()
    assert uncorrected.dropped == (Dropped(draft="t-own", reason=NO_BACKING),)


def test_suggestion_category_is_dropped_even_when_an_outside_person_raised_it():
    ep = episode("ep", [event("p1", 2, PAT, thread="t-p")])
    made, _ = drafts(ep, SPEC)
    reply = FindingsReply.model_validate(good_reply(["t-p"], category="suggestions_nits"))
    done = bind_findings(reply, made, ep, SPEC)
    assert done.claims == ()
    assert done.dropped == (Dropped(draft="t-p", reason="category suggestions_nits"),)


def test_agent_draft_without_candidates_is_dropped_before_any_ask():
    ep = episode("ep3", [event("b1", 12, BOT, thread="t-bot", subject="s2", unit="main.tf")])
    made, _ = drafts(ep, SPEC)
    assert [d.candidates for d in made] == [()]
    kept, dropped = pre_ask_drop(made, ep)
    assert kept == ()
    assert dropped == (Dropped(draft="t-bot", reason=NO_FIX),)


def test_owner_draft_without_candidates_is_dropped_but_an_outside_person_draft_is_kept():
    ep = episode(
        "ep",
        [event("o1", 22, OLIVIA, thread="t-own", subject="s2"), event("p1", 23, PAT, thread="t-out", subject="s2")],
    )
    made, _ = drafts(ep, SPEC)
    kept, dropped = pre_ask_drop(made, ep)
    assert [d.id for d in kept] == ["t-out"]
    assert dropped == (Dropped(draft="t-own", reason=NO_FIX),)


def test_events_after_close_and_edits_after_close_make_no_drafts():
    ep = episode(
        "ep5",
        [
            event("late", 150, PAT, thread="t-late"),
            event("edge", 100, PAT, thread="t-edge"),
            event("edited", 5, PAT, thread="t-edited", edited=120),
            event("ok", 6, PAT, thread="t-ok", edited=50),
            event("ok-reply", 8, OLIVIA, "fixing it", thread="t-ok"),
            event("late-reply", 130, OLIVIA, "thanks", thread="t-ok"),
        ],
        closed=100,
    )
    made, dropped = drafts(ep, SPEC)
    assert [(d.id, [e.id for e in d.events]) for d in made] == [("t-ok", ["ok", "ok-reply"])]
    assert dropped == ()


def test_a_reply_is_never_promoted_to_opener_when_the_opener_is_edited_after_close():
    ep = episode(
        "ep",
        [
            event("opener", 5, PAT, thread="t", edited=150),
            event("reply", 7, PAT, "agreed with the first comment on this thread", thread="t"),
        ],
        closed=100,
    )
    assert drafts(ep, SPEC) == ((), ())


def test_opener_without_a_known_state_is_dropped_with_a_reason():
    ep = episode("ep", [event("p1", 2, PAT, thread="t-p", subject=None)])
    assert drafts(ep, SPEC) == ((), (Dropped(draft="t-p", reason="raised on an unknown state"),))


def test_a_draft_offers_only_the_first_six_later_changes_of_its_unit():
    states = [state(i, {"main.tf": f"edit {i}\n"}) for i in range(9)]
    ep = episode("ep", [event("p1", 2, PAT, thread="t-p")], states=states)
    (draft,), _ = drafts(ep, SPEC)
    assert draft.candidates == ("s1", "s2", "s3", "s4", "s5", "s6")


def test_a_long_hunk_keeps_only_the_lines_nearest_the_comment():
    hunk = "\n".join(f"line {i}" for i in range(50))
    assert hunk_tail(hunk, limit=3) == "[47 earlier lines not shown]\nline 47\nline 48\nline 49"
    assert hunk_tail("a\nb", limit=3) == "a\nb"


def test_only_the_opener_must_match_and_a_lone_event_is_its_own_draft():
    ep = episode(
        "ep",
        [
            event("opener", 2, PAT, thread="t"),
            event("system-reply", 3, Actor(id="ci-runner", kind="system"), "plan failed", thread="t"),
            event("lone", 4, PAT, unit=None),
            event("not-evidence", 5, PAT, kind="review", thread=None),
        ],
    )
    made, _ = drafts(ep, SPEC)
    assert [(d.id, [e.id for e in d.events]) for d in made] == [("t", ["opener", "system-reply"]), ("lone", ["lone"])]
    assert made[1].candidates == ()


def test_actor_overrides_reclassify_before_evidence_is_selected():
    mislabelled = Actor(id="ci-runner", kind="person")
    ep = episode("ep", [event("c1", 2, mislabelled, thread="t-ci"), event("p1", 3, PAT, thread="t-p")])
    assert apply_actors(ep, {"ci-runner": "system"}).events[0].actor == Actor(id="ci-runner", kind="system")
    made, _ = drafts(ep, SPEC)
    assert [d.id for d in made] == ["t-p"]

    promoted = WorkflowSpec.model_validate(findings_spec(Path("x"), actors={"pat": "agent"}))
    by_id = {d.id: d for d in drafts(ep, promoted)[0]}
    assert by_id["t-p"].events[0].actor == Actor(id="pat", kind="agent")


def test_rounds_prefer_the_state_where_more_claims_hold():
    ep = episode("ep", [event("o0", 2, OLIVIA, thread="d0", subject="s0"), event("o1", 12, OLIVIA, thread="d1", subject="s1")])
    made, _ = drafts(ep, SPEC)
    first = finding("f-1", ("d0",), "low", "s2")
    second = finding("f-2", ("d1",), "low", "s2")
    ranked = rounds(ep, made, (first, second), SPEC)
    assert [(r.state.id, [c.id for c in r.claims]) for r in ranked] == [("s1", ["f-1", "f-2"]), ("s0", ["f-1"])]


def test_rounds_break_a_tie_by_the_most_severe_claim_raised_on_the_state():
    states = [state(0, {"main.tf": "a"}), state(1, {"main.tf": "b"}), state(2, {"main.tf": "c"})]
    ep = episode("ep", [event("o0", 2, OLIVIA, thread="d0", subject="s0"), event("o1", 12, OLIVIA, thread="d1", subject="s1")], states=states)
    made, _ = drafts(ep, SPEC)
    minor = finding("f-minor", ("d0",), "low", "s1")
    major = finding("f-major", ("d1",), "critical", "s2")
    ranked = rounds(ep, made, (minor, major), SPEC)
    assert [r.state.id for r in ranked] == ["s1", "s0"]


def test_rounds_put_an_outside_person_ahead_of_everything_else():
    ep = episode(
        "ep",
        [
            event("o0", 2, OLIVIA, thread="d0", subject="s0"),
            event("o0b", 3, OLIVIA, thread="d0b", subject="s0"),
            event("p1", 12, PAT, thread="d1", subject="s1"),
        ],
    )
    made, _ = drafts(ep, SPEC)
    claims = (
        finding("f-a", ("d0",), "critical", "s1"),
        finding("f-b", ("d0b",), "critical", "s1"),
        finding("f-c", ("d1",), "low", "s2"),
    )
    assert [r.state.id for r in rounds(ep, made, claims, SPEC)] == ["s1", "s0"]


def test_a_claim_does_not_hold_at_or_after_its_correction():
    ep = episode("ep", [event("p0", 2, PAT, thread="d0", subject="s0"), event("p2", 22, PAT, thread="d2", subject="s2", unit="other.tf")])
    made, _ = drafts(ep, SPEC)
    fixed_early = finding("f-1", ("d0", "d2"), "high", "s2")
    ranked = rounds(ep, made, (fixed_early,), SPEC)
    assert [r.state.id for r in ranked] == ["s0"]


def test_build_case_hides_evidence_and_events_after_the_pin():
    spec = WorkflowSpec.model_validate(
        findings_spec(Path("x"), cut={"strategy": "best_round", "visible_kinds": ["issue_comment"], "case_attrs": ["number"]},
                      family={"attr": "title", "pattern": "[A-Z]{2,}-[0-9]+"})
    )
    ep = episode(
        "ep",
        [
            event("thread-open", 2, PAT, thread="t"),
            event("thread-reply", 3, OLIVIA, "answer", kind="issue_comment", thread="t"),
            event("early-note", 4, OLIVIA, "context", kind="issue_comment", thread=None),
            event("late-note", 14, OLIVIA, "after the next revision", kind="issue_comment", thread=None),
            event("not-visible", 5, OLIVIA, "a review", kind="review", thread=None),
        ],
        attrs={"number": 7, "title": "INFRA-12 tune retries", "secret": "x"},
    )
    case = build_case(ep, ep.state("s0"), {"episode_id": "ep", "state_id": "s0"}, spec)
    assert case.id == "ep--s0"
    assert [e.id for e in case.visible] == ["early-note"]
    assert case.attrs == {"number": 7}
    assert case.family_id == "INFRA-12"
    assert case.channel == "review-thread"
    assert case.revision_at == ep.state("s0").at


def test_both_shipped_specs_load():
    review = load_spec(SPECS_DIR / "infra-pr-review.yaml")
    approval = load_spec(SPECS_DIR / "infra-pr-approval.yaml")
    assert (review.name, review.label.shape, review.cut.strategy) == ("infra-pr-review", "findings", "best_round")
    assert (approval.name, approval.label.shape, approval.cut.strategy) == ("infra-pr-approval", "verdict", "first_evidence")


def test_a_broken_spec_raises_a_spec_error(tmp_path):
    from evalminer.spec import SpecError

    bad = tmp_path / "bad.yaml"
    bad.write_text("name: only-a-name\n")
    with pytest.raises(SpecError):
        load_spec(bad)
