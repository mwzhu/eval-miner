"""Pure functions from an episode to drafts, ranked rounds and cases. No model, no I/O."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Iterable, Mapping, NamedTuple

from evalminer.cases import Case, Claim, Draft, Dropped, Finding
from evalminer.spec import EventSelector, FindingsLabel, WorkflowSpec
from evalminer.timeline import Actor, ActorKind, Episode, Event, State

UNKNOWN_STATE = "raised on an unknown state"
# Bounds the labelling ask when a unit keeps changing after a concern. A fix lands soon after
# the concern, so the first few later changes are where it is.
MAX_CANDIDATES = 6


class Thread(NamedTuple):
    id: str
    events: tuple[Event, ...]
    """Live events only, opener first."""


@dataclass(frozen=True)
class Round:
    state: State
    claims: tuple[Claim, ...]
    """The claims that hold at `state`."""


def apply_actors(episode: Episode, overrides: Mapping[str, ActorKind]) -> Episode:
    """Reclassify actors by exact id. Idempotent."""

    def relabel(actor: Actor) -> Actor:
        kind = overrides.get(actor.id)
        return actor if kind is None or kind == actor.kind else Actor(id=actor.id, kind=kind)

    if not overrides:
        return episode
    return episode.model_copy(
        update={
            "owner": relabel(episode.owner),
            "events": tuple(e.model_copy(update={"actor": relabel(e.actor)}) for e in episode.events),
        }
    )


def is_outside(event: Event, owner: Actor) -> bool:
    return event.actor.kind == "person" and event.actor.id != owner.id


def matches(event: Event, selector: EventSelector, owner: Actor) -> bool:
    if event.kind not in selector.kinds or event.actor.kind == "system":
        return False
    if event.actor.kind not in selector.actors:
        return False
    if selector.exclude_owner and event.actor.id == owner.id:
        return False
    for name, allowed in selector.attrs.items():
        value = event.attrs.get(name)
        if not isinstance(value, str) or value not in allowed:
            return False
    return True


def _live(event: Event, episode: Episode) -> bool:
    """Later events and later edits can carry hindsight, so they do not exist."""
    closed = episode.closed_at
    if closed is None:
        return True
    return event.at < closed and (event.edited_at is None or event.edited_at <= closed)


def live_events(episode: Episode) -> list[Event]:
    return [e for e in sorted(episode.events, key=lambda e: e.at) if _live(e, episode)]


def evidence_threads(episode: Episode, spec: WorkflowSpec) -> list[Thread]:
    episode = apply_actors(episode, spec.actors)
    groups: dict[tuple[str, str], list[Event]] = {}
    for event in sorted(episode.events, key=lambda e: e.at):
        key = ("thread", event.thread) if event.thread is not None else ("event", event.id)
        groups.setdefault(key, []).append(event)
    threads = []
    for (_, name), group in groups.items():
        opener = group[0]
        # An opener that is late or edited after close takes its whole thread with it.
        # Promoting a reply to opener would turn a reply into evidence.
        if not _live(opener, episode) or not matches(opener, spec.evidence, episode.owner):
            continue
        threads.append(Thread(name, tuple(e for e in group if _live(e, episode))))
    return threads


def drafts(episode: Episode, spec: WorkflowSpec) -> tuple[tuple[Draft, ...], tuple[Dropped, ...]]:
    episode = apply_actors(episode, spec.actors)
    ordinal = {s.id: s.ordinal for s in episode.states}
    made: list[Draft] = []
    dropped: list[Dropped] = []
    for thread in evidence_threads(episode, spec):
        opener = thread.events[0]
        if opener.subject is None:
            dropped.append(Dropped(draft=thread.id, reason=UNKNOWN_STATE))
            continue
        candidates = ()
        if opener.unit is not None:
            candidates = tuple(
                s.id
                for s in episode.states
                if s.ordinal > ordinal[opener.subject] and opener.unit in s.changes
            )[:MAX_CANDIDATES]
        made.append(
            Draft(
                id=thread.id,
                events=thread.events,
                raised_on=opener.subject,
                unit=opener.unit,
                anchor=opener.anchor,
                candidates=candidates,
            )
        )
    return tuple(made), tuple(dropped)


def rounds(
    episode: Episode, drafts: tuple[Draft, ...], claims: tuple[Claim, ...], spec: WorkflowSpec
) -> list[Round]:
    """Candidate pins, best first, each with the claims that hold there."""
    by_id = {d.id: d for d in drafts}
    ordinal = {s.id: s.ordinal for s in episode.states}

    def holds(claim: Claim, at: int) -> bool:
        fixed = None
        if isinstance(claim, Finding) and claim.corrected_by is not None:
            fixed = ordinal[claim.corrected_by]
        return (fixed is None or at < fixed) and any(ordinal[by_id[c].raised_on] <= at for c in claim.cites)

    if spec.cut.strategy == "first_evidence":
        order = {d.id: i for i, d in enumerate(drafts)}
        picks = sorted(
            ((by_id[c], claim) for claim in claims for c in claim.cites),
            key=lambda pick: (pick[0].events[0].at, order[pick[0].id]),
        )
        firsts: dict[str, Round] = {}
        for draft, claim in picks:
            firsts.setdefault(draft.raised_on, Round(episode.state(draft.raised_on), (claim,)))
        return list(firsts.values())

    severities = spec.label.severities if isinstance(spec.label, FindingsLabel) else ()

    def rank(claim: Claim) -> int:
        if isinstance(claim, Finding) and claim.severity in severities:
            return severities.index(claim.severity)
        return len(severities)

    scored = []
    for state in episode.states:
        raised = [
            (claim, by_id[cite])
            for claim in claims
            for cite in claim.cites
            if by_id[cite].raised_on == state.id and holds(claim, state.ordinal)
        ]
        if not raised:
            continue
        here = list(dict.fromkeys(claim for claim, _ in raised))
        held = tuple(c for c in claims if holds(c, state.ordinal))
        outside = any(is_outside(draft.events[0], episode.owner) for _, draft in raised)
        key = (not outside, -len(held), -len(here), min(rank(c) for c in here), state.ordinal)
        scored.append((key, Round(state, held)))
    return [r for _, r in sorted(scored, key=lambda s: s[0])]


def control_state(episode: Episode, spec: WorkflowSpec) -> str | None:
    """The state a control case pins, or None when the episode is not a control.

    It is the latest state a `require` event was made on. Pinning a later state would call a
    revision clean that nobody looked at.
    """
    controls = spec.cut.controls
    if controls is None or not episode.states:
        return None
    episode = apply_actors(episode, spec.actors)
    if evidence_threads(episode, spec):
        return None
    if controls.terminal and episode.terminal not in controls.terminal:
        return None
    events = live_events(episode)
    if controls.forbid is not None and any(matches(e, controls.forbid, episode.owner) for e in events):
        return None
    seen = [
        episode.state(e.subject).ordinal
        for e in events
        if e.subject is not None and matches(e, controls.require, episode.owner)
    ]
    return episode.states[max(seen)].id if seen else None


def control_order(episodes: Iterable[Episode]) -> list[Episode]:
    """Stable and not biased by date: sorted by a hash of the id."""
    return sorted(episodes, key=lambda e: (hashlib.sha256(e.id.encode()).hexdigest(), e.id))


def build_case(
    episode: Episode, state: State, pin: dict[str, str], spec: WorkflowSpec, *, is_control: bool = False
) -> Case:
    episode = apply_actors(episode, spec.actors)
    hidden = {e.id for thread in evidence_threads(episode, spec) for e in thread.events}
    successor = next((s for s in episode.states if s.ordinal == state.ordinal + 1), None)
    visible = tuple(
        e
        for e in live_events(episode)
        if e.kind in spec.cut.visible_kinds
        and e.id not in hidden
        and (successor is None or e.at < successor.at)
    )
    return Case(
        id=f"{episode.id}--{state.id}",
        episode_id=episode.id,
        state_id=state.id,
        pin=pin,
        revision_at=state.at,
        visible=visible,
        family_id=_family(episode, spec),
        channel=spec.label.channel,
        is_control=is_control,
        attrs={k: episode.attrs[k] for k in spec.cut.case_attrs if k in episode.attrs},
    )


def _family(episode: Episode, spec: WorkflowSpec) -> str:
    family = spec.family
    if family.attr is None or family.pattern is None or family.attr not in episode.attrs:
        return episode.id
    found = re.search(family.pattern, str(episode.attrs[family.attr]))
    return found.group(0) if found else episode.id
