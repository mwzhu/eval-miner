"""Build a small, fully synthetic finished run by driving the real miner with a fake model.

`build_findings_run` and `build_verdict_run` return a run directory that has the same files as a
real one: spec.lock.yaml, episodes.json, ledger.jsonl and out/. Nothing here is real data.
"""

from __future__ import annotations

import random
import shlex
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from evalminer.cli import main
from evalminer.timeline import Actor, Episode, Event, State
from tests.workbench.synth_bank import BANK, REBUTTAL

BASE = datetime(2026, 3, 1, 9, 0, tzinfo=timezone.utc)
OWNERS = [Actor(id=name, kind="person") for name in ("olivia", "omar", "nia")]
PEOPLE = [Actor(id=name, kind="person") for name in ("pat", "quinn")]
BOT = Actor(id="reviewbot", kind="agent")
SYNTH_LLM = Path(__file__).with_name("synth_llm.py")

LABEL_PROMPT = "Restate findings. Severities: {severities}. Categories: {categories}.\n\n{episode}"
VERIFY_PROMPT = "Check each claim.\n\n{case}"
INPUT_TEMPLATE = "Review change {attrs[number]} at {pin[state_id]}.\nRevision time: {revision_at}"


def _at(minutes: float) -> datetime:
    return BASE + timedelta(minutes=minutes)


def _episode(index: int, rng: random.Random) -> Episode:
    owner = rng.choice(OWNERS)
    start = index * 600
    picks = rng.sample(BANK, k=rng.choice([0, 0, 1, 1, 2, 2, 3]))
    units = sorted({p.unit for p in picks} | {"README.md"})
    fixed = {p.unit for p in picks if rng.random() < 0.6}
    states = (
        State(id=f"e{index}s0", ordinal=0, at=_at(start), summary="first push", changes={u: f"+ first version of {u}\n" for u in units}),
        State(id=f"e{index}s1", ordinal=1, at=_at(start + 60), summary="address review", changes={u: f"+ reworked {u}\n" for u in sorted(fixed)} or {"README.md": "+ wording\n"}),
        State(id=f"e{index}s2", ordinal=2, at=_at(start + 120), summary="final touch", changes={"README.md": "+ note\n"}),
    )
    events: list[Event] = []
    for n, pick in enumerate(picks):
        raiser = BOT if rng.random() < 0.55 else rng.choice([p for p in PEOPLE if p.id != owner.id])
        thread = f"t-{index}-{n}"
        url = f"https://example.test/change/{1000 + index}#thread-{n}"
        events.append(
            Event(id=f"{thread}-a", at=_at(start + 10 + n), actor=raiser, kind="inline_comment", body=pick.body,
                  subject=states[0].id, unit=pick.unit, anchor=f"L{10 + n}", thread=thread, url=url)
        )
        roll = rng.random()
        if roll < 0.12 and not pick.drop:
            events.append(
                Event(id=f"{thread}-b", at=_at(start + 20 + n), actor=owner, kind="inline_comment",
                      body=f"{REBUTTAL} this is handled by the wrapper module, which already covers the case.",
                      subject=states[0].id, unit=pick.unit, thread=thread, url=url)
            )
        elif roll < 0.5:
            events.append(
                Event(id=f"{thread}-b", at=_at(start + 20 + n), actor=owner, kind="inline_comment",
                      body="Good catch, fixing in the next push.", subject=states[0].id, unit=pick.unit, thread=thread, url=url)
            )
    if not picks or rng.random() < 0.3:
        events.append(
            Event(id=f"rv-{index}", at=_at(start + 130), actor=rng.choice([p for p in PEOPLE if p.id != owner.id]),
                  kind="review", body="", subject=states[2].id, url=f"https://example.test/change/{1000 + index}#review",
                  attrs={"state": "APPROVED" if rng.random() < 0.85 else "CHANGES_REQUESTED"})
        )
    return Episode(
        id=f"synth--{1000 + index}", url=f"https://example.test/change/{1000 + index}", owner=owner,
        opened_at=_at(start - 5), closed_at=_at(start + 200), terminal="merged" if rng.random() < 0.9 else "closed",
        states=states, events=tuple(sorted(events, key=lambda e: e.at)),
        attrs={"number": 1000 + index, "title": f"Change {1000 + index} to {', '.join(units[:2])}"},
    )


def write_episodes(path: Path, *, episodes: int = 48, seed: int = 7) -> Path:
    rng = random.Random(seed)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(_episode(i, rng).model_dump_json() + "\n" for i in range(episodes)))
    return path


def _spec(source: Path, name: str, evidence: dict, cut: dict, label: dict, gates: list) -> dict:
    return {
        "name": name, "description": "synthetic", "source": {"kind": "timeline_jsonl", "options": {"path": str(source)}},
        "actors": {"ci-runner": "system"}, "evidence": evidence, "cut": cut, "label": label, "gates": gates,
        "export": {"kind": "case_yaml", "options": {"file": "cases.yaml", "purpose": "capability", "input_template": INPUT_TEMPLATE}},
    }


def _mine(root: Path, spec: dict) -> Path:
    spec_path, run_dir = root / "spec.yaml", root / "run"
    spec_path.write_text(yaml.safe_dump(spec, sort_keys=False))
    cmd = shlex.join([sys.executable, str(SYNTH_LLM)])
    code = main(["run", str(spec_path), "--run-dir", str(run_dir), "--cache", str(root / "cache"), "--llm", "exec", "--llm-cmd", cmd])
    if code != 0:
        raise RuntimeError(f"synthetic mining run exited {code}")
    return run_dir


def build_findings_run(root: Path, *, episodes: int = 48, seed: int = 7) -> Path:
    """A findings-shaped run: several findings per case, dropped drafts, controls and gate rejections."""
    root.mkdir(parents=True, exist_ok=True)
    source = write_episodes(root / "episodes.jsonl", episodes=episodes, seed=seed)
    approvals = {"kinds": ["review"], "actors": ["person"], "exclude_owner": True, "attrs": {"state": ["APPROVED"]}}
    return _mine(
        root,
        _spec(
            source, "synthetic-review",
            evidence={"kinds": ["inline_comment"], "actors": ["person", "agent"]},
            cut={"strategy": "best_round", "max_per_episode": 2, "case_attrs": ["number"],
                 "controls": {"max": 4, "require": approvals, "terminal": ["merged"]}},
            label={"shape": "findings", "channel": "review-thread", "prompt": LABEL_PROMPT,
                   "severities": ["critical", "high", "medium", "low"], "categories": ["correctness", "security_safety"]},
            gates=[{"gate": "size"}, {"gate": "no_leak", "max_shared_words": 40}, {"gate": "verify", "prompt": VERIFY_PROMPT}],
        ),
    )


def build_verdict_run(root: Path, *, episodes: int = 48, seed: int = 7) -> Path:
    """A verdict-shaped run: one approve or request_changes claim per case, no model involved."""
    root.mkdir(parents=True, exist_ok=True)
    source = write_episodes(root / "episodes.jsonl", episodes=episodes, seed=seed)
    return _mine(
        root,
        _spec(
            source, "synthetic-approval",
            evidence={"kinds": ["review"], "actors": ["person"], "exclude_owner": True,
                      "attrs": {"state": ["APPROVED", "CHANGES_REQUESTED"]}},
            cut={"strategy": "first_evidence", "case_attrs": ["number"]},
            label={"shape": "verdict", "channel": "first-human-review", "value_attr": "state",
                   "values": {"APPROVED": "approve", "CHANGES_REQUESTED": "request_changes"}},
            gates=[{"gate": "no_leak"}],
        ),
    )


if __name__ == "__main__":
    out = Path(sys.argv[1])
    print(build_findings_run(out / "findings"))
    print(build_verdict_run(out / "verdict"))
