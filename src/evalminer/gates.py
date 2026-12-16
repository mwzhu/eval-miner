"""Gates keep a case out of the set when it would leak its answer, is too big, or is not supported.

A gate that cannot decide blocks the case. Nothing here passes by default.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from textwrap import indent
from typing import Mapping, Sequence

from evalminer.cases import Case, Claim, Draft, Dropped, Finding, VerifyReply
from evalminer.exporters import Exporter
from evalminer.labelling import clip
from evalminer.llm import Ask, Rejected
from evalminer.sources import Source
from evalminer.spec import Gate, NoLeakGate, SizeGate, VerifyGate
from evalminer.timeline import Episode, State

MATERIAL_CHARS = 8000
"""Per unit, in the verify prompt. The size gate bounds the full material."""


@dataclass(frozen=True)
class Checked:
    reason: str | None
    material: dict[str, str]


@dataclass(frozen=True)
class Verified:
    claims: tuple[Claim, ...]
    dropped: tuple[Dropped, ...]


def claim_units(claims: Sequence[Claim], drafts: Mapping[str, Draft]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(d.unit for c in claims for cite in c.cites if (d := drafts[cite]).unit))


def all_units(episode: Episode, state: State) -> tuple[str, ...]:
    return tuple(dict.fromkeys(u for s in episode.states if s.ordinal <= state.ordinal for u in s.changes))


def size(gate: SizeGate, material: Mapping[str, str]) -> str | None:
    chars = sum(len(text) for text in material.values())
    if len(material) > gate.max_units:
        return f"size: {len(material)} units, limit {gate.max_units}"
    if chars > gate.max_chars:
        return f"size: {chars} chars, limit {gate.max_chars}"
    return None


def _grams(text: str, run: int) -> list[tuple[str, ...]]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return [tuple(words[i : i + run]) for i in range(len(words) - run + 1)]


def no_leak(
    gate: NoLeakGate, exporter: Exporter, episode: Episode, case: Case, claims: Sequence[Claim]
) -> str | None:
    try:
        pinned = episode.state(case.state_id).ordinal
        for claim in claims:
            if isinstance(claim, Finding) and claim.corrected_by is not None:
                if pinned >= episode.state(claim.corrected_by).ordinal:
                    return f"no_leak: {case.state_id} is not before {claim.id} correction {claim.corrected_by}"
    except KeyError as error:
        return f"no_leak: unknown state {error}"
    try:
        rendered = exporter.render_input(case)
    except Exception as error:  # an exporter that cannot render cannot be checked
        return f"no_leak: cannot render the input: {error}"
    run = gate.max_shared_words + 1
    grams = {
        gram: claim.id
        for claim in claims
        if isinstance(claim, Finding)
        for text in (claim.title, claim.statement, claim.quote)
        for gram in _grams(text, run)
    }
    for gram in _grams(rendered, run):
        if gram in grams:
            return (
                f"no_leak: the input shares more than {gate.max_shared_words} words "
                f"with {grams[gram]}: {' '.join(gram)}"
            )
    return None


def check_static(
    gates: Sequence[Gate],
    *,
    source: Source,
    exporter: Exporter,
    episode: Episode,
    case: Case,
    claims: Sequence[Claim],
    drafts: Sequence[Draft],
) -> Checked:
    """Run the gates that need no model, in spec order. Returns the material they read."""
    state = episode.state(case.state_id)
    units = all_units(episode, state) if case.is_control else claim_units(claims, {d.id: d for d in drafts})
    material: dict[str, str] = {}
    if (units or case.is_control) and any(isinstance(g, (SizeGate, VerifyGate)) for g in gates):
        try:
            material = dict(source.material(episode, state, units))
        except Exception as error:  # a source that cannot read the material cannot be gated
            return Checked(f"material unavailable: {error}", {})
    for gate in gates:
        if isinstance(gate, SizeGate):
            reason = size(gate, material)
        elif isinstance(gate, NoLeakGate):
            reason = no_leak(gate, exporter, episode, case, claims)
        else:
            continue
        if reason is not None:
            return Checked(reason, material)
    return Checked(None, material)


def render_case(
    episode: Episode,
    state: State,
    claims: Sequence[Claim],
    drafts: Mapping[str, Draft],
    material: Mapping[str, str],
) -> str:
    blocks = []
    for claim in claims:
        lines = [f"CLAIM {claim.id}"]
        if isinstance(claim, Finding):
            lines += ["statement:", indent(claim.statement, "    ")]
        else:
            lines.append(f"verdict: {claim.value}")
        lines.append("evidence:")
        for cite in claim.cites:
            draft = drafts[cite]
            lines.append(f"  thread {draft.id} (unit {draft.unit or '-'}, raised on {draft.raised_on}):")
            for event in draft.events:
                lines.append(f"    - {event.actor.id} ({event.actor.kind}):")
                lines.append(indent(event.body, "        "))
        if isinstance(claim, Finding) and claim.corrected_by is not None:
            fix = episode.state(claim.corrected_by)
            units = dict.fromkeys(u for c in claim.cites if (u := drafts[c].unit) in fix.changes)
            for unit in units:
                lines.append(f"  correcting change {fix.id} in {unit}:")
                lines.append(indent(clip(fix.changes[unit]), "    "))
        blocks.append("\n".join(lines))
    blocks.append(f"MATERIAL at pinned revision {state.id}")
    blocks += [f"== {unit} ==\n{clip(text, MATERIAL_CHARS)}" for unit, text in material.items()]
    return "\n\n".join(blocks)


def verify_ask(
    gate: VerifyGate,
    episode: Episode,
    case: Case,
    claims: Sequence[Claim],
    drafts: Mapping[str, Draft],
    material: Mapping[str, str],
) -> Ask:
    ids = [c.id for c in claims]

    def check(reply: VerifyReply) -> None:
        seen = Counter(c.claim for c in reply.checks)
        errors = [f"claim {i} has no check" for i in ids if i not in seen]
        errors += [f"unknown claim {i}" for i in seen if i not in ids]
        errors += [f"claim {i} has {n} checks, expected one" for i, n in seen.items() if n > 1 and i in ids]
        if errors:
            raise Rejected("; ".join(errors))

    rendering = render_case(episode, episode.state(case.state_id), claims, drafts, material)
    return Ask("verify", gate.prompt.replace("{case}", rendering), VerifyReply, check=check)


def apply_verify(reply: VerifyReply, claims: Sequence[Claim]) -> Verified:
    """Keep the supported claims. Drafts only an unsupported claim cited are reported as dropped."""
    supported = {c.claim for c in reply.checks if c.supported}
    reasons = {c.claim: c.reason for c in reply.checks}
    kept = tuple(c for c in claims if c.id in supported)
    still_cited = {cite for c in kept for cite in c.cites}
    dropped = {
        cite: Dropped(draft=cite, reason=f"unsupported: {reasons[c.id]}")
        for c in claims
        if c.id not in supported
        for cite in c.cites
        if cite not in still_cited
    }
    return Verified(kept, tuple(dropped.values()))
