from pathlib import Path

import pytest
from pydantic import ValidationError

from evalminer.cases import Admitted, Case, ClaimCheck, Finding, VerifyReply
from evalminer.gates import apply_verify, no_leak, size, verify_ask
from evalminer.llm import Rejected
from evalminer.mining import drafts
from evalminer.sources.timeline_jsonl import TimelineJsonl
from evalminer.spec import NoLeakGate, SizeGate, VerifyGate, WorkflowSpec
from tests.core.helpers import PAT, QUOTE, STATEMENT, StubExporter, at, episode, event, findings_spec, write_jsonl

EP = episode("e", [event("p1", 2, PAT, thread="t-p")])


def claim(corrected_by: str | None = None, quote: str = QUOTE, id: str = "f-1") -> Finding:
    return Finding(
        id=id,
        cites=("t-p",),
        title="Retry loop has no backoff",
        statement=STATEMENT,
        severity="high",
        category="correctness",
        quote=quote,
        corrected_by=corrected_by,
        backing="person",
    )


def case(state_id: str = "s1", note: str = "", control: bool = False) -> Case:
    return Case(
        id=f"e--{state_id}",
        episode_id="e",
        state_id=state_id,
        pin={"episode_id": "e", "state_id": state_id},
        revision_at=at(10),
        family_id="e",
        channel="review-thread",
        is_control=control,
        attrs={"note": note},
    )


GATE = NoLeakGate(gate="no_leak", max_shared_words=8)


def test_no_leak_rejects_a_long_shared_word_run_and_allows_exactly_the_limit():
    exporter = StubExporter({})
    nine = "retry loop never backs off, so a failing dependency"
    eight = "retry loop never backs off, so a failing"
    leak = no_leak(GATE, exporter, EP, case(note=f"Heads up. {nine} in this change."), (claim(),))
    assert leak == "no_leak: the input shares more than 8 words with f-1: retry loop never backs off so a failing dependency"
    assert no_leak(GATE, exporter, EP, case(note=f"Heads up. {eight} in this change."), (claim(),)) is None


def test_no_leak_also_checks_the_title_and_the_statement():
    exporter = StubExporter({})
    note = "Trigger: the dependency returns errors for more than a few seconds."
    reason = no_leak(GATE, exporter, EP, case(note=note), (claim(),))
    assert reason is not None and reason.startswith("no_leak: the input shares more than 8 words")


def test_no_leak_requires_the_pin_to_be_before_every_correction():
    exporter = StubExporter({})
    assert no_leak(GATE, exporter, EP, case("s1"), (claim(corrected_by="s2"),)) is None
    assert no_leak(GATE, exporter, EP, case("s2"), (claim(corrected_by="s2"),)) == (
        "no_leak: s2 is not before f-1 correction s2"
    )


def test_no_leak_blocks_when_it_cannot_decide():
    class Broken(StubExporter):
        def render_input(self, case: Case) -> str:
            raise RuntimeError("template error")

    assert no_leak(GATE, Broken({}), EP, case(), (claim(),)) == "no_leak: cannot render the input: template error"
    assert no_leak(GATE, StubExporter({}), EP, case("s9"), (claim(),)) == "no_leak: unknown state 's9'"


def test_admitted_refuses_a_control_with_claims_and_a_case_without_claims_that_is_not_a_control():
    with pytest.raises(ValidationError):
        Admitted(case=case(control=True), claims=(claim(),))
    with pytest.raises(ValidationError):
        Admitted(case=case(control=False), claims=())
    assert Admitted(case=case(control=True)).claims == ()


def test_size_counts_units_and_characters():
    gate = SizeGate(gate="size", max_units=2, max_chars=10)
    assert size(gate, {"a": "12345", "b": "12345"}) is None
    assert size(gate, {"a": "1", "b": "1", "c": "1"}) == "size: 3 units, limit 2"
    assert size(gate, {"a": "123456", "b": "12345"}) == "size: 11 chars, limit 10"


def test_verify_ask_names_each_claim_and_rejects_a_reply_that_misses_one(tmp_path):
    spec = WorkflowSpec.model_validate(findings_spec(Path("x")))
    ep = episode("e", [event("p1", 2, PAT, thread="t-p")])
    made, _ = drafts(ep, spec)
    source = TimelineJsonl({"path": str(write_jsonl(tmp_path / "e.jsonl", [ep]))}, tmp_path)
    material = source.material(ep, ep.state("s1"), ["main.tf"])
    ask = verify_ask(VerifyGate(gate="verify", prompt="Check.\n\n{case}"), ep, case(), (claim(corrected_by="s2"),), {d.id: d for d in made}, material)

    assert ask.prompt.count("CLAIM f-1\n") == 1
    assert "correcting change s2 in main.tf:\n    resource a2" in ask.prompt
    assert "== main.tf ==\nresource a" in ask.prompt
    with pytest.raises(Rejected, match="claim f-1 has no check"):
        ask.check(VerifyReply(checks=[]))
    with pytest.raises(Rejected, match="unknown claim f-9"):
        ask.check(VerifyReply(checks=[ClaimCheck(claim="f-1", supported=True, reason="r"), ClaimCheck(claim="f-9", supported=True, reason="r")]))
    ask.check(VerifyReply(checks=[ClaimCheck(claim="f-1", supported=True, reason="r")]))


def test_apply_verify_removes_unsupported_claims_and_reports_their_drafts():
    kept, removed = claim(id="f-1"), Finding(**{**claim(id="f-2").model_dump(), "cites": ("t-q",)})
    reply = VerifyReply(
        checks=[
            ClaimCheck(claim="f-1", supported=True, reason="shown"),
            ClaimCheck(claim="f-2", supported=False, reason="adds a detail the thread never gave"),
        ]
    )
    done = apply_verify(reply, (kept, removed))
    assert [c.id for c in done.claims] == ["f-1"]
    assert [(d.draft, d.reason) for d in done.dropped] == [("t-q", "unsupported: adds a detail the thread never gave")]
