"""What mining produces: drafts of evidence, claims bound to that evidence, and admitted cases.

A claim can only be built from drafts, and a draft can only be built from episode events, so
there is no route for a model to add ground truth that no person or later change produced.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from evalminer.timeline import Event, Frozen


class Draft(Frozen):
    """One piece of evidence the labeller must account for: a thread, or a lone event."""

    id: str
    events: tuple[Event, ...] = Field(min_length=1)
    """Opener first, then replies, all before the episode ended."""
    raised_on: str
    """State.id the opener was looking at."""
    unit: str | None = None
    anchor: str | None = None
    candidates: tuple[str, ...] = ()
    """State.ids after `raised_on` that changed `unit`, in order. A correction is one of these."""


class Finding(Frozen):
    kind: Literal["finding"] = "finding"
    id: str
    cites: tuple[str, ...] = Field(min_length=1)
    """Draft ids."""
    title: str
    statement: str
    severity: str
    category: str
    quote: str
    """Copied verbatim from the opener of a cited draft."""
    corrected_by: str | None = None
    """State.id of the later state that fixed it."""
    backing: Literal["person", "corrected"]
    """Why this is admissible: an outside person raised it, or a later state corrected it."""
    evidence_urls: tuple[str, ...] = ()


class Verdict(Frozen):
    kind: Literal["verdict"] = "verdict"
    id: str
    cites: tuple[str, ...] = Field(min_length=1)
    value: str
    evidence_urls: tuple[str, ...] = ()


class Written(BaseModel):
    """A reference answer that a model or a person wrote. Only the expert's judgement backs it."""

    model_config = ConfigDict(frozen=True, extra="allow")
    __pydantic_extra__: dict[str, str] = Field(init=False)
    """The topic's tags, flat, so a tag correction is applied like any other claim field."""
    kind: Literal["answer"] = "answer"
    id: str
    text: str
    points: tuple[str, ...] = ()
    cites: tuple[str, ...] = ()
    """Always empty. The workbench reads it on every claim when it moves to a new run."""


Claim = Annotated[Finding | Verdict | Written, Field(discriminator="kind")]


class Dropped(Frozen):
    draft: str
    reason: str


class Case(Frozen):
    """The answer-free half. Everything an evaluated model may see comes from here."""

    id: str
    episode_id: str
    state_id: str
    pin: dict[str, str]
    """Source-defined coordinates that reproduce the input exactly."""
    revision_at: datetime
    visible: tuple[Event, ...] = ()
    family_id: str
    channel: str
    is_control: bool = False
    attrs: dict[str, JsonValue] = {}
    """Answer-free episode attributes an exporter may put in its input template."""


class Admitted(Frozen):
    case: Case
    claims: tuple[Claim, ...] = ()

    @model_validator(mode="after")
    def _separated(self) -> Admitted:
        if self.case.is_control != (not self.claims):
            raise ValueError(f"{self.case.id}: a case is a control exactly when it has no claims")
        return self


class LedgerRow(Frozen):
    """One line of a run's ledger.jsonl: one per case, or one per episode that produced none."""

    episode_id: str
    status: Literal["skipped", "rejected", "pending", "admitted", "control"]
    reason: str = ""
    case_id: str | None = None
    state_id: str | None = None
    pin: dict[str, str] = {}
    claims: tuple[Claim, ...] = ()
    dropped: tuple[Dropped, ...] = ()


class FindingReply(BaseModel):
    cites: list[str]
    title: str
    statement: str
    severity: str
    category: str
    quote: str
    corrected_by: str | None = None


class DroppedReply(BaseModel):
    draft: str
    reason: str


class FindingsReply(BaseModel):
    """What the labelling model returns for one episode."""

    findings: list[FindingReply]
    dropped: list[DroppedReply]


class ClaimCheck(BaseModel):
    claim: str
    supported: bool
    reason: str


class VerifyReply(BaseModel):
    """What the verifying model returns for one case."""

    checks: list[ClaimCheck]
