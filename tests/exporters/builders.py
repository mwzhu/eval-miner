"""Synthetic cases for exporter tests. Nothing here comes from a real repository."""

from __future__ import annotations

from datetime import datetime, timezone

from evalminer.cases import Admitted, Case, Finding, Verdict

REPO = "acme/infra"
HEAD_A, BASE_A = "a1" * 20, "b2" * 20
HEAD_B, BASE_B = "c3" * 20, "d4" * 20
HEAD_C, BASE_C = "e5" * 20, "f6" * 20

TEMPLATE = "Review {pin[repo]} PR #{attrs[number]} at {pin[head_sha]} on top of {pin[base_sha]}, as of {revision_at}."

REVIEW_OPTIONS = {
    "input_template": TEMPLATE,
    "areas": ["infrastructure"],
    "context_tier": "Unknown",
    "readiness": "Unknown",
    "control_source_label": "approved-without-review-threads",
}

STATEMENT = (
    "Queue retention is too short\n"
    "The queue keeps messages for only 30 seconds.\n"
    "Trigger: a consumer is offline for one minute.\n"
    "Impact: messages are dropped before they are read.\n"
    "Feasible correction: set retention to 3600 seconds."
)


def make_case(
    pr: int,
    head: str = HEAD_A,
    base: str = BASE_A,
    *,
    control: bool = False,
    family: str | None = None,
    channel: str = "review-thread",
    at: datetime | None = None,
) -> Case:
    return Case(
        id=f"acme--infra--{pr}--{head}",
        episode_id=f"acme--infra--{pr}",
        state_id=head,
        pin={"repo": REPO, "head_sha": head, "base_sha": base},
        revision_at=at or datetime(2026, 10, 20, 12, 30, tzinfo=timezone.utc),
        family_id=family or f"INFRA-{pr}",
        channel=channel,
        is_control=control,
        attrs={"number": pr},
    )


def make_finding(
    key: str = "0123456789ab",
    *,
    statement: str = STATEMENT,
    urls: tuple[str, ...] = ("https://example.test/thread/1",),
    severity: str = "high",
    category: str = "correctness",
) -> Finding:
    return Finding(
        id=f"f-{key}",
        cites=("d-1",),
        title=statement.splitlines()[0],
        statement=statement,
        severity=severity,
        category=category,
        quote="the queue keeps messages for only thirty seconds before dropping them",
        backing="person",
        evidence_urls=urls,
    )


def make_verdict(value: str = "approve", *, urls: tuple[str, ...] = ()) -> Verdict:
    return Verdict(id="v-1", cites=("d-1",), value=value, evidence_urls=urls)


def finding_case(pr: int = 10, *findings: Finding, **kwargs: object) -> Admitted:
    return Admitted(case=make_case(pr, **kwargs), claims=findings or (make_finding(),))  # type: ignore[arg-type]


def control_case(pr: int = 11, **kwargs: object) -> Admitted:
    return Admitted(case=make_case(pr, control=True, **kwargs))  # type: ignore[arg-type]
