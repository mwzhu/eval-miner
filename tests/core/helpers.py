"""Synthetic episodes, specs and a stub exporter. Every name and sentence here is made up."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

import yaml

from evalminer.cases import Admitted, Case
from evalminer.cli import main
from evalminer.exporters import Expected
from evalminer.timeline import Actor, Episode, Event, State

BASE = datetime(2026, 3, 1, 9, 0, tzinfo=timezone.utc)

OLIVIA = Actor(id="olivia", kind="person")
PAT = Actor(id="pat", kind="person")
BOT = Actor(id="reviewbot", kind="agent")
CI = Actor(id="ci-runner", kind="system")

DEFECT = "The retry loop never backs off, so a failing dependency gets hammered until it falls over."
QUOTE = "retry loop never backs off, so a failing dependency gets hammered"
STATEMENT = "\n".join(
    [
        "Retry loop has no backoff",
        "The retry loop re-sends immediately after every failure.",
        "Trigger: the dependency returns errors for more than a few seconds.",
        "Impact: the dependency is overloaded and the outage grows.",
        "Feasible correction: add exponential backoff with jitter.",
    ]
)


def at(minutes: float) -> datetime:
    return BASE + timedelta(minutes=minutes)


def event(
    id: str,
    minute: float,
    actor: Actor,
    body: str = DEFECT,
    *,
    kind: str = "inline_comment",
    subject: str | None = "s0",
    unit: str | None = "main.tf",
    thread: str | None = None,
    edited: float | None = None,
    **attrs: Any,
) -> Event:
    return Event(
        id=id,
        at=at(minute),
        edited_at=None if edited is None else at(edited),
        actor=actor,
        kind=kind,
        body=body,
        subject=subject,
        unit=unit,
        thread=thread,
        attrs=attrs,
    )


def state(index: int, changes: dict[str, str] | None = None, summary: str = "") -> State:
    return State(id=f"s{index}", ordinal=index, at=at(index * 10), summary=summary, changes=changes or {})


def episode(
    id: str,
    events: Sequence[Event],
    *,
    states: Sequence[State] | None = None,
    owner: Actor = OLIVIA,
    terminal: str | None = "merged",
    closed: float | None = 100,
    attrs: dict[str, Any] | None = None,
) -> Episode:
    states = states or [
        state(0, {"main.tf": "resource a\n"}),
        state(1, {"other.tf": "resource b\n"}),
        state(2, {"main.tf": "resource a2\n"}),
    ]
    return Episode(
        id=id,
        owner=owner,
        opened_at=at(-5),
        closed_at=None if closed is None else at(closed),
        terminal=terminal,
        states=tuple(states),
        events=tuple(events),
        attrs=attrs or {},
    )


def write_jsonl(path: Path, episodes: Sequence[Episode]) -> Path:
    path.write_text("".join(e.model_dump_json() + "\n" for e in episodes))
    return path


class StubExporter:
    """Renders the pin and one answer-free attr. Writes the admitted cases as JSON."""

    def __init__(self, options: dict[str, Any]) -> None:
        self.options = options

    def render_input(self, case: Case) -> str:
        return f"Review {case.pin['episode_id']} at {case.pin['state_id']}. {case.attrs.get('note', '')}"

    def write(self, admitted: Sequence[Admitted], out_dir: Path, run_info: dict[str, Any]) -> dict[str, Path]:
        body = {
            "run_info": run_info,
            "cases": [
                {
                    "id": a.case.id,
                    "control": a.case.is_control,
                    "claims": [c.model_dump(mode="json") for c in a.claims],
                }
                for a in admitted
            ],
        }
        path = out_dir / "cases.json"
        path.write_text(json.dumps(body, indent=2))
        return {"cases": path}

    def parse_expected(self, path: Path) -> list[Expected]:
        return []


STUB = "tests.core.helpers:StubExporter"


def findings_spec(source: Path, **over: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "name": "test-findings",
        "description": "synthetic",
        "source": {"kind": "timeline_jsonl", "options": {"path": str(source)}},
        "actors": {"ci-runner": "system"},
        "evidence": {"kinds": ["inline_comment"], "actors": ["person", "agent"]},
        "cut": {"strategy": "best_round"},
        "label": {
            "shape": "findings",
            "channel": "review-thread",
            "severities": ["critical", "high", "medium", "low"],
            "categories": ["correctness", "security_safety", "suggestions_nits"],
            "drop_categories": ["suggestions_nits"],
            "prompt": "Restate findings. Severities: {severities}. Categories: {categories}.\n\n{episode}",
        },
        "gates": [{"gate": "size"}, {"gate": "no_leak", "max_shared_words": 8}],
        "export": {"kind": "stub"},
    }
    spec.update(over)
    return spec


def verdict_spec(source: Path, **over: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "name": "test-verdict",
        "description": "synthetic",
        "source": {"kind": "timeline_jsonl", "options": {"path": str(source)}},
        "actors": {"ci-runner": "system"},
        "evidence": {
            "kinds": ["review"],
            "actors": ["person"],
            "exclude_owner": True,
            "attrs": {"state": ["APPROVED", "CHANGES_REQUESTED"]},
        },
        "cut": {"strategy": "first_evidence", "case_attrs": ["number"]},
        "label": {
            "shape": "verdict",
            "channel": "first-human-review",
            "value_attr": "state",
            "values": {"APPROVED": "approve", "CHANGES_REQUESTED": "request_changes"},
        },
        "gates": [{"gate": "no_leak"}],
        "export": {"kind": "stub"},
    }
    spec.update(over)
    return spec


def write_spec(path: Path, spec: dict[str, Any]) -> Path:
    path.write_text(yaml.safe_dump(spec, sort_keys=False))
    return path


def run_cli(spec: Path, run_dir: Path, cache: Path, *extra: str) -> int:
    return main(["run", str(spec), "--run-dir", str(run_dir), "--cache", str(cache), *extra])


def good_reply(
    cites: Sequence[str],
    *,
    corrected_by: str | None = None,
    quote: str = QUOTE,
    severity: str = "high",
    category: str = "correctness",
    dropped: Sequence[dict[str, str]] = (),
) -> dict[str, Any]:
    return {
        "findings": [
            {
                "cites": list(cites),
                "title": STATEMENT.splitlines()[0],
                "statement": STATEMENT,
                "severity": severity,
                "category": category,
                "quote": quote,
                "corrected_by": corrected_by,
            }
        ],
        "dropped": list(dropped),
    }


def pending_files(run_dir: Path) -> list[dict[str, Any]]:
    folder = run_dir / "llm" / "pending"
    return [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))] if folder.exists() else []


def draft_ids(pending: dict[str, Any]) -> list[str]:
    return re.findall(r"^DRAFT (\S+)$", pending["prompt"], flags=re.MULTILINE)


def claim_ids(pending: dict[str, Any]) -> list[str]:
    return re.findall(r"^CLAIM (\S+)$", pending["prompt"], flags=re.MULTILINE)


def answer(pending: dict[str, Any], reply: dict[str, Any]) -> None:
    path = Path(pending["answer_path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(reply))


def ledger(run_dir: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (run_dir / "ledger.jsonl").read_text().splitlines()]
