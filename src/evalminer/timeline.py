"""The one shape every source maps its history into.

An episode is one past occurrence of the workflow. It has ordered states (revisions of the
thing being worked on) and timestamped events (what actors said or did while looking at a
state). Nothing in this module knows about any source system or output format.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, JsonValue, model_validator


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


ActorKind = Literal["person", "agent", "system"]
"""person: a human. agent: an automated reviewer whose claims need backing.
system: automation whose output is never evidence."""


class Actor(Frozen):
    id: str
    kind: ActorKind


class State(Frozen):
    id: str
    ordinal: int
    at: datetime
    summary: str = ""
    changes: dict[str, str] = {}
    """unit -> text of what this state changed in that unit. May be truncated."""
    attrs: dict[str, JsonValue] = {}


class Event(Frozen):
    id: str
    at: datetime
    edited_at: datetime | None = None
    actor: Actor
    kind: str
    body: str = ""
    subject: str | None = None
    """State.id the actor was looking at, when the source records it."""
    unit: str | None = None
    anchor: str | None = None
    thread: str | None = None
    url: str | None = None
    attrs: dict[str, JsonValue] = {}


class Episode(Frozen):
    id: str
    url: str | None = None
    owner: Actor
    opened_at: datetime
    closed_at: datetime | None = None
    terminal: str | None = None
    """How the episode ended, in the source's words. None means it is still open."""
    states: tuple[State, ...]
    events: tuple[Event, ...]
    attrs: dict[str, JsonValue] = {}

    @model_validator(mode="after")
    def _consistent(self) -> Episode:
        ids = [s.id for s in self.states]
        if len(set(ids)) != len(ids):
            raise ValueError(f"{self.id}: duplicate state ids")
        if [s.ordinal for s in self.states] != list(range(len(self.states))):
            raise ValueError(f"{self.id}: state ordinals must run 0..n-1 in order")
        known = set(ids)
        for event in self.events:
            if event.subject is not None and event.subject not in known:
                raise ValueError(f"{self.id}: event {event.id} points at unknown state {event.subject}")
        stamps = [self.opened_at, *(s.at for s in self.states), *(e.at for e in self.events)]
        if any(stamp.tzinfo is None for stamp in stamps):
            raise ValueError(f"{self.id}: every timestamp needs a timezone")
        return self

    def state(self, state_id: str) -> State:
        for state in self.states:
            if state.id == state_id:
                return state
        raise KeyError(state_id)
