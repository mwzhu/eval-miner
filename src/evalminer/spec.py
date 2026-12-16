"""A workflow is a spec file. Adding a workflow means writing one of these, not code."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import Field, JsonValue, ValidationError

from evalminer.timeline import ActorKind, Frozen


class SpecError(Exception):
    pass


class PluginRef(Frozen):
    kind: str
    options: dict[str, JsonValue] = {}


class EventSelector(Frozen):
    kinds: tuple[str, ...] = Field(min_length=1)
    actors: tuple[ActorKind, ...] = ("person", "agent")
    exclude_owner: bool = False
    attrs: dict[str, tuple[str, ...]] = {}
    """attr name -> allowed values. An event matches when every listed attr has an allowed value."""


class Controls(Frozen):
    """Episodes with no evidence at all that still ended well. Exported with no claims."""

    max: int = Field(ge=0)
    require: EventSelector
    forbid: EventSelector | None = None
    terminal: tuple[str, ...] = ()
    """Allowed ways for the episode to have ended. Empty means any."""


class Cut(Frozen):
    strategy: Literal["best_round", "first_evidence"]
    """best_round: pin the state where the most surviving claims hold, outside people first.
    first_evidence: pin the state the earliest piece of evidence was looking at."""
    max_per_episode: int = Field(default=1, ge=1)
    visible_kinds: tuple[str, ...] = ()
    case_attrs: tuple[str, ...] = ()
    """Episode attrs copied onto the case. Only list attrs that give nothing away."""
    controls: Controls | None = None


class FindingsLabel(Frozen):
    shape: Literal["findings"]
    channel: str
    prompt: str
    severities: tuple[str, ...] = Field(min_length=1)
    """Most severe first."""
    categories: tuple[str, ...] = Field(min_length=1)
    drop_categories: tuple[str, ...] = ()

    def choices(self) -> dict[str, tuple[str, ...]]:
        """Claim fields a reviewer may correct, with the allowed values. A dropped category is not a correction."""
        kept = tuple(c for c in self.categories if c not in self.drop_categories)
        return {"severity": self.severities, "category": kept}


class VerdictLabel(Frozen):
    shape: Literal["verdict"]
    channel: str
    value_attr: str
    values: dict[str, str]
    """event attr value -> verdict written to the eval set."""

    def choices(self) -> dict[str, tuple[str, ...]]:
        """Claim fields a reviewer may correct, with the allowed values."""
        return {"value": tuple(dict.fromkeys(self.values.values()))}


class WrittenLabel(Frozen):
    shape: Literal["written"]
    channel: str = "studio"
    tags: dict[str, tuple[str, ...]]
    """tag name -> allowed values."""

    def choices(self) -> dict[str, tuple[str, ...]]:
        return self.tags


Label = Annotated[FindingsLabel | VerdictLabel | WrittenLabel, Field(discriminator="shape")]


class SizeGate(Frozen):
    gate: Literal["size"]
    max_units: int = 400
    max_chars: int = 2_000_000


class NoLeakGate(Frozen):
    gate: Literal["no_leak"]
    max_shared_words: int = 8
    """Longest run of words the rendered input may share with any claim text."""


class VerifyGate(Frozen):
    gate: Literal["verify"]
    prompt: str


Gate = Annotated[SizeGate | NoLeakGate | VerifyGate, Field(discriminator="gate")]


class Family(Frozen):
    """Cases in one family must land in one split. Default: one family per episode."""

    attr: str | None = None
    pattern: str | None = None
    """Regex run over the episode attr. The first match is the family key."""


class WorkflowSpec(Frozen):
    name: str
    version: int = 1
    description: str
    source: PluginRef
    actors: dict[str, ActorKind] = {}
    """actor id -> kind, overriding what the source guessed."""
    evidence: EventSelector
    cut: Cut
    label: Label
    gates: tuple[Gate, ...] = ()
    family: Family = Family()
    export: PluginRef


def load_spec(path: Path) -> WorkflowSpec:
    try:
        raw = yaml.safe_load(Path(path).read_text())
        return WorkflowSpec.model_validate(raw)
    except (OSError, yaml.YAMLError, ValidationError) as error:
        raise SpecError(f"{path}: {error}") from error
