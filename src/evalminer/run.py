"""One run: a pure function of the spec, the frozen episode ids and the caches.

There is no progress state. Model asks are issued in two waves across the whole run, all label
asks first and then verify asks for the cases that got that far. A rerun recomputes everything
from the caches and converges on the same files.
"""

from __future__ import annotations

import json
import shutil
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml

from evalminer import gates, report
from evalminer.cases import Admitted, Case, Claim, Draft, Dropped, LedgerRow
from evalminer.exporters import Exporter, make_exporter
from evalminer.labelling import bind_findings, findings_ask, label_verdicts, pre_ask_drop
from evalminer.llm import Ask, Failed, Oracle, Pending
from evalminer.mining import (
    apply_actors,
    build_case,
    control_order,
    drafts,
    evidence_threads,
    control_state,
    rounds,
)
from evalminer.sources import Source, Unpinnable, make_source
from evalminer.spec import FindingsLabel, SpecError, VerdictLabel, VerifyGate, WorkflowSpec, load_spec
from evalminer.store import Store, write_atomic
from evalminer.timeline import Episode

DEFAULT_CACHE = Path.home() / ".cache" / "evalminer"
NO_EVIDENCE = "no evidence"
ALL_DROPPED = "all drafts dropped"
NO_CLAIM = "no claim survived labelling"
NOT_SELECTED = "control candidate not selected"

Status = Literal["done", "pending", "nothing_admitted"]


class UsageError(Exception):
    pass


@dataclass(frozen=True)
class RunResult:
    status: Status
    counts: dict[str, int]
    """Ledger rows by status."""
    pending: int
    """Model asks waiting for an answer."""
    admitted: int
    """Admitted cases plus controls."""
    failed: int
    """Model asks that got no acceptable answer. Their episodes are rejected."""
    paths: dict[str, Path]


@dataclass
class Work:
    """A case on its way to a ledger row."""

    case: Case
    claims: tuple[Claim, ...]
    material: dict[str, str]
    row: LedgerRow | None = None
    ask: Ask | None = None


@dataclass
class Plan:
    episode: Episode
    drafts: tuple[Draft, ...]
    dropped: list[Dropped]
    ask: Ask | None = None
    askable: tuple[Draft, ...] = ()
    claims: tuple[Claim, ...] = ()
    had_drafts: bool = False
    slots: list[LedgerRow | Work] = field(default_factory=list)

    def row(self, status: str, reason: str = "", work: Work | None = None) -> LedgerRow:
        case = work.case if work else None
        return LedgerRow(
            episode_id=self.episode.id,
            status=status,  # type: ignore[arg-type]
            reason=reason,
            case_id=case.id if case else None,
            state_id=case.state_id if case else None,
            pin=case.pin if case else {},
            claims=work.claims if work else (),
            dropped=tuple(self.dropped),
        )


@dataclass
class Context:
    spec: WorkflowSpec
    source: Source
    exporter: Exporter
    oracle: Oracle
    census: report.Census


def run(
    spec_path: Path,
    run_dir: Path,
    llm: str = "batch",
    llm_cmd: str | None = None,
    cache_dir: Path | None = None,
    limit: int | None = None,
) -> RunResult:
    spec = load_spec(Path(spec_path))
    if llm not in ("batch", "exec"):
        raise UsageError(f"unknown --llm backend {llm!r}; use batch or exec")
    if llm == "exec" and not llm_cmd:
        raise UsageError("--llm exec needs --llm-cmd")
    _require_placeholders(spec)
    run_dir = Path(run_dir).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    cache = Path(cache_dir).expanduser() if cache_dir else DEFAULT_CACHE
    write_atomic(run_dir / "spec.lock.yaml", yaml.safe_dump(spec.model_dump(mode="json"), sort_keys=False))

    source = make_source(spec.source, cache)
    ctx = Context(
        spec,
        source,
        make_exporter(spec.export),
        Oracle(run_dir, backend=llm, cmd=llm_cmd, store=Store(cache)),  # type: ignore[arg-type]
        report.Census(spec.actors),
    )
    ids = _frozen_ids(run_dir, spec, source)[:limit]
    plans = [_plan(source.load(episode_id), ctx) for episode_id in ids]
    _label(plans, ctx)
    _cut(plans, ctx)
    _controls(plans, ctx)
    _verify(plans, ctx)
    ctx.oracle.prune()
    return _finish(run_dir, plans, ctx)


def _require_placeholders(spec: WorkflowSpec) -> None:
    """A prompt without its placeholder would ask a model about evidence it cannot see."""
    if isinstance(spec.label, FindingsLabel) and "{episode}" not in spec.label.prompt:
        raise SpecError(f"{spec.name}: label.prompt needs an {{episode}} placeholder")
    for gate in spec.gates:
        if isinstance(gate, VerifyGate) and "{case}" not in gate.prompt:
            raise SpecError(f"{spec.name}: the verify gate prompt needs a {{case}} placeholder")


def _frozen_ids(run_dir: Path, spec: WorkflowSpec, source: Source) -> list[str]:
    path = run_dir / "episodes.json"
    declared = json.loads(spec.source.model_dump_json())
    if path.exists():
        frozen = json.loads(path.read_text())
        if frozen["source"] != declared:
            raise UsageError(f"{path} was frozen for a different source; use a new run dir")
        return frozen["ids"]
    ids = source.discover()
    write_atomic(path, json.dumps({"source": declared, "ids": ids}, indent=2))
    return ids


def _plan(raw: Episode, ctx: Context) -> Plan:
    spec = ctx.spec
    ctx.census.see(raw.owner)
    for event in raw.events:
        ctx.census.see(event.actor, events=1)
    episode = apply_actors(raw, spec.actors)
    for thread in evidence_threads(episode, spec):
        ctx.census.see(thread.events[0].actor, drafts=1)
    made, unknown = drafts(episode, spec)
    return Plan(episode, made, list(unknown), had_drafts=bool(made or unknown))


def _label(plans: list[Plan], ctx: Context) -> None:
    spec = ctx.spec
    if isinstance(spec.label, VerdictLabel):
        for plan in plans:
            done = label_verdicts(plan.drafts, spec)
            plan.claims = done.claims
            plan.dropped += done.dropped
        return
    assert isinstance(spec.label, FindingsLabel)
    asking = []
    for plan in plans:
        plan.askable, pre = pre_ask_drop(plan.drafts, plan.episode)
        plan.dropped += pre
        if plan.askable:
            plan.ask = findings_ask(plan.askable, plan.episode, spec)
            asking.append(plan)
        elif plan.had_drafts:
            plan.slots.append(plan.row("skipped", ALL_DROPPED))
    for plan, outcome in zip(asking, ctx.oracle.ask([p.ask for p in asking if p.ask]), strict=True):
        if isinstance(outcome, Pending):
            plan.slots.append(plan.row("pending", "label ask pending"))
        elif isinstance(outcome, Failed):
            plan.slots.append(plan.row("rejected", f"label failed: {outcome.reason}"))
        else:
            done = bind_findings(outcome, plan.askable, plan.episode, spec)  # type: ignore[arg-type]
            plan.claims = done.claims
            plan.dropped += done.dropped


def _case_work(
    plan: Plan, state_id: str, claims: tuple[Claim, ...], ctx: Context
) -> LedgerRow | Work:
    spec, episode = ctx.spec, plan.episode
    state = episode.state(state_id)
    try:
        pin = ctx.source.pin(episode, state)
    except Unpinnable as error:
        return plan.row("rejected", str(error) or "unpinnable")
    case = build_case(episode, state, pin, spec, is_control=not claims)
    checked = gates.check_static(
        spec.gates,
        source=ctx.source,
        exporter=ctx.exporter,
        episode=episode,
        case=case,
        claims=claims,
        drafts=plan.drafts,
    )
    work = Work(case, claims, checked.material)
    if checked.reason is not None:
        return plan.row("rejected", checked.reason, work)
    return work


def _cut(plans: list[Plan], ctx: Context) -> None:
    for plan in plans:
        if not plan.claims:
            continue
        for chosen in rounds(plan.episode, plan.drafts, plan.claims, ctx.spec)[: ctx.spec.cut.max_per_episode]:
            plan.slots.append(_case_work(plan, chosen.state.id, chosen.claims, ctx))


def _controls(plans: list[Plan], ctx: Context) -> None:
    controls = ctx.spec.cut.controls
    if controls is None:
        return
    states = {p.episode.id: control_state(p.episode, ctx.spec) for p in plans if not p.slots}
    candidates = {p.episode.id: p for p in plans if states.get(p.episode.id) is not None}
    taken = 0
    for episode in control_order(p.episode for p in candidates.values()):
        plan = candidates[episode.id]
        if taken >= controls.max:
            plan.slots.append(plan.row("skipped", NOT_SELECTED))
            continue
        slot = _case_work(plan, states[episode.id], (), ctx)
        taken += isinstance(slot, Work)
        plan.slots.append(slot)


def _verify(plans: list[Plan], ctx: Context) -> None:
    gate = next((g for g in ctx.spec.gates if isinstance(g, VerifyGate)), None)
    waiting: list[tuple[Plan, Work]] = []
    for plan in plans:
        by_id = {d.id: d for d in plan.drafts}
        for work in (s for s in plan.slots if isinstance(s, Work)):
            if gate is not None and work.claims:
                work.ask = gates.verify_ask(gate, plan.episode, work.case, work.claims, by_id, work.material)
                waiting.append((plan, work))
            else:
                work.row = plan.row("control" if work.case.is_control else "admitted", work=work)
    asks = [work.ask for _, work in waiting if work.ask]
    for (plan, work), outcome in zip(waiting, ctx.oracle.ask(asks), strict=True):
        if isinstance(outcome, Pending):
            work.row = plan.row("pending", "verify ask pending", work)
        elif isinstance(outcome, Failed):
            work.row = plan.row("rejected", f"verify failed: {outcome.reason}", work)
        else:
            verified = gates.apply_verify(outcome, work.claims)  # type: ignore[arg-type]
            plan.dropped += verified.dropped
            work.claims = verified.claims
            if work.claims:
                work.row = plan.row("admitted", work=work)
            else:
                work.row = plan.row("rejected", "verify: no claim supported", work)


def _finish(run_dir: Path, plans: list[Plan], ctx: Context) -> RunResult:
    spec, oracle = ctx.spec, ctx.oracle
    rows: list[LedgerRow] = []
    admitted: list[Admitted] = []
    for plan in plans:
        if not plan.slots:
            plan.slots.append(plan.row("skipped", NO_CLAIM if plan.had_drafts else NO_EVIDENCE))
        for slot in plan.slots:
            if isinstance(slot, Work):
                assert slot.row is not None
                rows.append(slot.row)
                if slot.row.status in ("admitted", "control"):
                    admitted.append(Admitted(case=slot.case, claims=slot.claims))
            else:
                rows.append(slot)
    counts = Counter(r.status for r in rows)
    pending = len(oracle.pending)
    status: Status = "pending" if pending else ("done" if admitted else "nothing_admitted")

    write_atomic(run_dir / "ledger.jsonl", "".join(r.model_dump_json() + "\n" for r in rows))
    summary = report.build(spec, rows, ctx.census.rows(), pending, status)
    write_atomic(run_dir / "report.json", report.to_json(summary))
    write_atomic(run_dir / "report.md", report.to_markdown(summary))
    paths = {name: run_dir / name for name in ("ledger.jsonl", "report.md", "report.json")}

    pending_md = run_dir / "PENDING.md"
    if pending or oracle.failed:
        write_atomic(pending_md, report.pending_markdown(oracle.pending.values(), oracle.failed.values()))
        paths["PENDING.md"] = pending_md
    else:
        pending_md.unlink(missing_ok=True)

    out = run_dir / "out"
    if status == "done":
        info = {"spec": spec.name, "spec_version": spec.version, "cases": len(admitted)}
        _write_out(run_dir, ctx.exporter, admitted, info)
        paths["out"] = out
    else:
        shutil.rmtree(out, ignore_errors=True)
    return RunResult(status, dict(counts), pending, len(admitted), len(oracle.failed), paths)


def _write_out(run_dir: Path, exporter: Exporter, admitted: list[Admitted], info: dict) -> None:
    scratch, out, old = run_dir / ".out.tmp", run_dir / "out", run_dir / ".out.old"
    for path in (scratch, old):
        shutil.rmtree(path, ignore_errors=True)
    scratch.mkdir()
    exporter.write(admitted, scratch, info)
    if out.exists():
        out.rename(old)
    scratch.rename(out)
    shutil.rmtree(old, ignore_errors=True)
