"""Turn drafts into claims. A model restates findings and code checks every word of the reply.

Verdicts need no model: the label is an attribute of the evidence event itself.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass
from textwrap import indent
from typing import Literal

from evalminer.cases import Claim, Draft, Dropped, Finding, FindingsReply, Verdict
from evalminer.llm import Ask, Rejected
from evalminer.mining import is_outside
from evalminer.spec import FindingsLabel, VerdictLabel, WorkflowSpec
from evalminer.timeline import Episode

CHANGE_CHARS = 2000
HUNK_LINES = 40
MIN_QUOTE_WORDS = 8
MAX_ERRORS = 8
STATEMENT_PREFIXES = ("Trigger:", "Impact:", "Feasible correction:")
NO_FIX = "no later change could have fixed it"
NO_BACKING = "no outside person raised it and nothing corrected it"


@dataclass(frozen=True)
class Labelled:
    claims: tuple[Claim, ...]
    dropped: tuple[Dropped, ...]


def claim_id(prefix: str, cites: tuple[str, ...] | list[str]) -> str:
    digest = hashlib.sha256("\n".join(sorted(cites)).encode()).hexdigest()
    return f"{prefix}{digest[:12]}"


def pre_ask_drop(
    drafts: tuple[Draft, ...], episode: Episode
) -> tuple[tuple[Draft, ...], tuple[Dropped, ...]]:
    """Drafts that no claim could ever be backed by: nobody outside raised it and nothing could fix it."""
    kept: list[Draft] = []
    dropped: list[Dropped] = []
    for draft in drafts:
        opener = draft.events[0].actor
        if (opener.kind == "agent" or opener.id == episode.owner.id) and not draft.candidates:
            dropped.append(Dropped(draft=draft.id, reason=NO_FIX))
        else:
            kept.append(draft)
    return tuple(kept), tuple(dropped)


def clip(text: str, limit: int = CHANGE_CHARS) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n[truncated {len(text) - limit} chars]"


def hunk_tail(hunk: str, limit: int = HUNK_LINES) -> str:
    """A source's hunk runs from the hunk start down to the commented line, so the end matters."""
    lines = hunk.splitlines()
    if len(lines) <= limit:
        return hunk
    return "\n".join([f"[{len(lines) - limit} earlier lines not shown]", *lines[-limit:]])


def render_drafts(drafts: tuple[Draft, ...], episode: Episode) -> str:
    blocks = []
    for draft in drafts:
        raised = episode.state(draft.raised_on)
        lines = [
            f"DRAFT {draft.id}",
            f"unit: {draft.unit or '-'}",
            f"anchor: {draft.anchor or '-'}",
            f"raised on: {raised.id} {raised.summary}".rstrip(),
            "events:",
        ]
        for event in draft.events:
            lines.append(f"- {event.actor.id} ({event.actor.kind}) at {event.at.isoformat()}")
            lines.append(indent(event.body, "    "))
        hunk = draft.events[0].attrs.get("diff_hunk")
        if isinstance(hunk, str) and hunk:
            lines += ["diff hunk:", indent(hunk_tail(hunk), "    ")]
        if not draft.candidates:
            lines.append("later revisions that changed this unit: none")
        else:
            lines.append("later revisions that changed this unit:")
            for state_id in draft.candidates:
                state = episode.state(state_id)
                lines.append(f"- {state.id} {state.summary}".rstrip())
                lines.append(indent(clip(state.changes.get(draft.unit or "", "")), "    "))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _findings_label(spec: WorkflowSpec) -> FindingsLabel:
    assert isinstance(spec.label, FindingsLabel)
    return spec.label


def findings_ask(drafts: tuple[Draft, ...], episode: Episode, spec: WorkflowSpec) -> Ask:
    label = _findings_label(spec)
    # Substitute the episode last so braces inside mined text are never read as placeholders.
    prompt = (
        label.prompt.replace("{severities}", ", ".join(label.severities))
        .replace("{categories}", ", ".join(label.categories))
        .replace("{episode}", render_drafts(drafts, episode))
    )
    return Ask(
        "label", prompt, FindingsReply, check=lambda reply: bind_findings(reply, drafts, episode, spec)
    )


def _words(text: str) -> str:
    return " ".join(text.split())


def _problems(reply: FindingsReply, by_id: dict[str, Draft], label: FindingsLabel) -> list[str]:
    errors: list[str] = []
    seen = Counter([c for f in reply.findings for c in f.cites] + [d.draft for d in reply.dropped])
    errors += [f"unknown draft id {i}" for i in seen if i not in by_id]
    errors += [f"draft {i} appears {n} times, expected exactly once" for i, n in seen.items() if n > 1 and i in by_id]
    errors += [f"draft {i} is in neither a finding's cites nor dropped" for i in by_id if i not in seen]
    for n, finding in enumerate(reply.findings, 1):
        tag = f"finding {n}"
        cited = [by_id[c] for c in finding.cites if c in by_id]
        if not finding.cites:
            errors.append(f"{tag} has no cites")
        quote = _words(finding.quote)
        if len(quote.split()) < MIN_QUOTE_WORDS:
            errors.append(f"{tag}: quote has {len(quote.split())} words, needs at least {MIN_QUOTE_WORDS}")
        elif not any(quote in _words(d.events[0].body) for d in cited):
            errors.append(f"{tag}: quote is not a verbatim span of a cited opening comment")
        if finding.corrected_by is not None and not any(finding.corrected_by in d.candidates for d in cited):
            errors.append(f"{tag}: corrected_by {finding.corrected_by} is not a candidate of any cited draft")
        if finding.severity not in label.severities:
            errors.append(f"{tag}: severity {finding.severity!r} is not one of {', '.join(label.severities)}")
        if finding.category not in label.categories:
            errors.append(f"{tag}: category {finding.category!r} is not one of {', '.join(label.categories)}")
        lines = [line.strip() for line in finding.statement.strip().splitlines()]
        if len(lines) != 5 or not all(lines):
            errors.append(f"{tag}: statement has {len(lines)} lines, needs exactly 5 non-empty lines")
        else:
            for line, prefix in zip(lines[2:], STATEMENT_PREFIXES, strict=True):
                if not line.startswith(prefix):
                    errors.append(f"{tag}: statement line must start with {prefix!r}")
    return errors


def _urls(drafts: list[Draft]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(e.url for d in drafts for e in d.events if e.url))


def bind_findings(
    reply: FindingsReply, drafts: tuple[Draft, ...], episode: Episode, spec: WorkflowSpec
) -> Labelled:
    """Check the reply against the drafts it was asked about, then bind each finding to its backing.

    Raises Rejected with every problem found. `drafts` is the set that was put in the prompt.
    """
    label = _findings_label(spec)
    by_id = {d.id: d for d in drafts}
    errors = _problems(reply, by_id, label)
    if errors:
        raise Rejected("; ".join(errors[:MAX_ERRORS]))

    order = {d.id: i for i, d in enumerate(drafts)}
    dropped = {d.draft: Dropped(draft=d.draft, reason=d.reason) for d in reply.dropped}
    kept: list[Finding] = []
    for item in reply.findings:
        cited = [by_id[c] for c in item.cites]
        backing: Literal["person", "corrected"] | None = None
        if any(is_outside(d.events[0], episode.owner) for d in cited):
            backing = "person"
        elif item.corrected_by is not None:
            backing = "corrected"
        if backing is None:
            reason = NO_BACKING
        elif item.category in label.drop_categories:
            reason = f"category {item.category}"
        else:
            kept.append(
                Finding(
                    id=claim_id("f-", item.cites),
                    cites=tuple(item.cites),
                    title=item.title.strip(),
                    statement=item.statement.strip(),
                    severity=item.severity,
                    category=item.category,
                    quote=item.quote.strip(),
                    corrected_by=item.corrected_by,
                    backing=backing,
                    evidence_urls=_urls(cited),
                )
            )
            continue
        dropped.update({c: Dropped(draft=c, reason=reason) for c in item.cites})
    kept.sort(key=lambda f: min(order[c] for c in f.cites))
    return Labelled(tuple(kept), tuple(sorted(dropped.values(), key=lambda d: order[d.draft])))


def label_verdicts(drafts: tuple[Draft, ...], spec: WorkflowSpec) -> Labelled:
    label = spec.label
    assert isinstance(label, VerdictLabel)
    verdicts: list[Claim] = []
    dropped: list[Dropped] = []
    for draft in drafts:
        raw = draft.events[0].attrs.get(label.value_attr)
        value = label.values.get(raw) if isinstance(raw, str) else None
        if value is None:
            dropped.append(Dropped(draft=draft.id, reason=f"{label.value_attr} {raw!r} has no verdict"))
            continue
        verdicts.append(
            Verdict(id=claim_id("v-", (draft.id,)), cites=(draft.id,), value=value, evidence_urls=_urls([draft]))
        )
    return Labelled(tuple(verdicts), tuple(dropped))
