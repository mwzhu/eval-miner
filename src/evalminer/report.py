"""Run reports. The actor census is how a spec owner finds accounts to classify in `spec.actors`."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any, Iterable, Mapping

from evalminer.cases import LedgerRow
from evalminer.llm import Failed, Pending
from evalminer.spec import WorkflowSpec
from evalminer.timeline import Actor

TOP_DROPPED = 20


class Census:
    def __init__(self, overrides: Mapping[str, str]) -> None:
        self._overrides = overrides
        self._rows: dict[str, dict[str, Any]] = {}

    def see(self, actor: Actor, *, events: int = 0, drafts: int = 0) -> None:
        """The kind recorded is the first one seen, which is the source's own guess."""
        row = self._rows.setdefault(actor.id, {"actor": actor.id, "kind": actor.kind, "events": 0, "drafts": 0})
        row["events"] += events
        row["drafts"] += drafts

    def rows(self) -> list[dict[str, Any]]:
        return [
            {**row, "spec": self._overrides.get(row["actor"], "")}
            for row in sorted(self._rows.values(), key=lambda r: (-r["events"], r["actor"]))
        ]


def build(
    spec: WorkflowSpec,
    rows: list[LedgerRow],
    census: list[dict[str, Any]],
    pending: int,
    status: str,
) -> dict[str, Any]:
    reasons = Counter((r.status, r.reason) for r in rows)
    dropped = Counter(d.reason for r in rows for d in r.dropped)
    return {
        "spec": spec.name,
        "version": spec.version,
        "status": status,
        "rows": len(rows),
        "pending": pending,
        "counts": dict(Counter(r.status for r in rows)),
        "reasons": [
            {"status": s, "reason": reason, "count": n} for (s, reason), n in sorted(reasons.items())
        ],
        "dropped": [{"reason": r, "count": n} for r, n in dropped.most_common(TOP_DROPPED)],
        "admitted": [
            {"case_id": r.case_id, "status": r.status, "claims": [c.id for c in r.claims]}
            for r in rows
            if r.status in ("admitted", "control")
        ],
        "census": census,
    }


def to_json(data: Mapping[str, Any]) -> str:
    return json.dumps(data, indent=2) + "\n"


def to_markdown(data: Mapping[str, Any]) -> str:
    out = [
        f"# Run report: {data['spec']} v{data['version']}",
        "",
        f"Status: {data['status']}. Ledger rows: {data['rows']}. Pending asks: {data['pending']}.",
        "",
        "## Status",
        "",
        "| status | rows |",
        "|---|---|",
        *[f"| {s} | {n} |" for s, n in sorted(data["counts"].items())],
        "",
        "## Reasons",
        "",
        "| status | reason | rows |",
        "|---|---|---|",
        *[f"| {r['status']} | {r['reason'] or '-'} | {r['count']} |" for r in data["reasons"]],
        "",
        "## Dropped drafts",
        "",
        "| reason | drafts |",
        "|---|---|",
        *[f"| {r['reason']} | {r['count']} |" for r in data["dropped"]],
        "",
        "## Admitted cases",
        "",
        *[f"- {a['case_id']} ({a['status']}, {len(a['claims'])} claims)" for a in data["admitted"]],
        "",
        "## Actor census",
        "",
        "| actor | kind | spec override | events | drafts opened |",
        "|---|---|---|---|---|",
        *[f"| {c['actor']} | {c['kind']} | {c['spec'] or '-'} | {c['events']} | {c['drafts']} |" for c in data["census"]],
        "",
    ]
    return "\n".join(out)


def pending_markdown(pending: Iterable[Pending], failed: Iterable[Failed]) -> str:
    pending, failed = list(pending), list(failed)
    out = [
        "# Pending model asks",
        "",
        "For each ask, write one JSON object matching `schema` in the pending file to the answer path.",
        "Then run the same command again. An answer that fails a check is moved to `llm/rejected/`",
        "and the ask comes back with `previous_error` set.",
        "",
    ]
    for item in pending:
        out += [f"## {item.purpose} {item.key[:12]}", "", f"- pending file: {item.pending_path}"]
        out += [f"- answer path: {item.answer_path}", f"- attempts so far: {item.attempts}"]
        if item.previous_error:
            out.append(f"- previous error: {item.previous_error}")
        out.append("")
    if failed:
        out += ["# Failed asks", "", "Three replies were rejected. With batch, write a valid answer to retry.", "With exec, delete the pending file to retry.", ""]
        for item in failed:
            out += [f"- {item.purpose} {item.key[:12]}: {item.reason} ({item.pending_path})"]
        out.append("")
    return "\n".join(out)
