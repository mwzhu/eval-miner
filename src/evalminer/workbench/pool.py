"""Build the pool from a finished run. The only importer of sources and mining in the workbench."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Literal, get_args, get_origin

from evalminer import mining
from evalminer.cases import Claim, LedgerRow
from evalminer.exporters import Exporter, make_exporter
from evalminer.sources import make_source
from evalminer.spec import WorkflowSpec, load_spec
from evalminer.store import write_atomic
from evalminer.timeline import Episode, Event
from evalminer.workbench.model import MAX_FACET_VALUES, OTHER, Facet, Item, ItemKind, ItemView, Pool, Remark


POOL_FORMAT = 4
"""Raise this when the import derives items or facets differently. An open review then sees a re-mined run and rebases."""


def fingerprint(run_dir: Path) -> str:
    """sha256 over the pool format, spec.lock.yaml, episodes.json and ledger.jsonl."""
    digest = hashlib.sha256(f"pool-format-{POOL_FORMAT}\n".encode())
    for name in ("spec.lock.yaml", "episodes.json", "ledger.jsonl"):
        digest.update((run_dir / name).read_bytes())
    return digest.hexdigest()


_CHOICE = 40
"""A claim label longer than this is its own heading. A shorter one is shown with its example."""


def _yes(flag: bool) -> str:
    return "yes" if flag else "no"


def _count(n: int, cap: int) -> str:
    return str(n) if n < cap else f"{cap}+"


def _remark(event: Event) -> Remark:
    hunk = event.attrs.get("diff_hunk")
    return Remark(
        actor=event.actor.id, actor_kind=event.actor.kind, at=event.at, body=event.body,
        url=event.url, unit=event.unit, anchor=event.anchor, hunk=hunk if isinstance(hunk, str) else None,
    )


def _evidence(events: tuple[Event, ...], owner: str) -> dict[str, str]:
    if not events:
        return {}
    opener, *replies = events
    facets = {
        "raised by": opener.actor.kind,
        "raiser": opener.actor.id,
        "raised by owner": _yes(opener.actor.id == owner),
        "replies": _count(len(replies), 2),
        "a person replied": _yes(any(e.actor.kind == "person" for e in replies)),
        "owner replied": _yes(any(e.actor.id == owner for e in replies)),
    }
    if opener.unit:
        path = PurePosixPath(opener.unit)
        facets["file type"] = path.suffix.lstrip(".") or "none"
        facets["top directory"] = path.parts[0] if len(path.parts) > 1 else "root"
    return facets


def _words(view: ItemView) -> tuple[str, ...]:
    parts = [view.heading, *view.texts.values(), view.input or "", *(r.body for r in view.thread)]
    return tuple(sorted(set(re.findall(r"\w+", " ".join(parts).lower()))))


def _claim_fields(claim: Claim) -> tuple[dict[str, str], dict[str, str]]:
    """Separate candidate editable fields from display text and optional-field indicators."""
    plain, optional = {}, {}
    for name, field in type(claim).model_fields.items():
        value = getattr(claim, name)
        if field.annotation is str and name != "id":
            plain[name] = value
        if get_origin(field.annotation) is Literal:
            optional[name] = str(value)
        if type(None) in get_args(field.annotation):
            optional[f"{name} set"] = _yes(value is not None)
    return plain, optional


def _bound(
    items: dict[str, Item], choices: dict[str, tuple[str, ...]], prose: set[str],
) -> dict[ItemKind, tuple[Facet, ...]]:
    """Derive each kind's vocabulary from distinct items, never from repeated ledger rows.

    A claim field the spec declares as a choice is always listed and editable. A claim's other text is prose and is
    never a facet. An item keeps the value of a facet that is not listed (one value in this pool), so a rule carried
    from another pool still matches it.
    """
    result = {}
    for kind in get_args(ItemKind):
        group = [item for item in items.values() if item.kind == kind]
        hidden = prose if kind == "claim" else set()
        counts = defaultdict(Counter)
        for item in group:
            for name, value in item.facets.items():
                if name not in hidden:
                    counts[name][value] += 1
        facets = []
        for name, counter in counts.items():
            seen = [key for key, _ in counter.most_common()]
            if kind == "claim" and name in choices:
                values = (*choices[name], *(v for v in seen if v not in choices[name]))
                facets.append(Facet(name=name, label=name.replace("_", " "), values=values, editable=True))
                continue
            if len(seen) < 2:
                continue
            if len(seen) > MAX_FACET_VALUES:
                seen = [v for v in seen if v != OTHER][:MAX_FACET_VALUES - 1] + [OTHER]
            facets.append(Facet(name=name, label=name.replace("_", " "), values=tuple(seen)))
        result[kind] = tuple(facets)
        listed = {facet.name: facet.values for facet in facets}
        for item in group:
            bounded = {name: value if name not in listed or value in listed[name] else OTHER
                       for name, value in item.facets.items() if name not in hidden}
            items[item.key] = item.model_copy(update={"facets": bounded})
    return result


def _claim_key(episode: str, claim: Claim) -> str:
    return f"claim:{episode}/{claim.id}"


def _offline(
    rows: list[LedgerRow], spec: WorkflowSpec, cache_dir: Path,
) -> tuple[dict[str, Episode], dict[tuple[str, str], tuple[Event, ...]], list[str]]:
    """Read only episodes with reviewable material and retain threads with unknown states."""
    source = make_source(spec.source, cache_dir, offline=True)
    problems = []
    episodes: dict[str, Episode] = {}
    threads = {}
    for eid in dict.fromkeys(r.episode_id for r in rows if r.case_id or r.dropped):
        try:
            episode = source.load(eid)
        except (OSError, LookupError, ValueError, TypeError) as error:
            problems.append(f"{eid} could not be loaded offline: {error}")
            continue
        episodes[eid] = episode
        for thread in mining.evidence_threads(episode, spec):
            threads[eid, thread.id] = thread.events

    return episodes, threads, problems


def _places(rows: Sequence[LedgerRow], episodes: Mapping[str, Episode]) -> dict[str, tuple[int, int]]:
    """case id -> (position, total) among the cases one episode gave, in state order.

    Two cases of one episode share a title. The position tells them apart on every screen.
    """
    groups: dict[str, dict[str, tuple[float, int]]] = defaultdict(dict)
    for index, row in enumerate(rows):
        if not row.case_id:
            continue
        rank = float("inf")
        episode = episodes.get(row.episode_id)
        if episode:
            try:
                rank = episode.state(row.state_id or "").ordinal
            except LookupError:
                pass
        groups[row.episode_id][row.case_id] = (rank, index)
    return {case: (n, len(group)) for group in groups.values()
            for n, case in enumerate(sorted(group, key=group.__getitem__), 1)}


def _case_item(
    row: LedgerRow, episode: Episode | None, spec: WorkflowSpec, exporter: Exporter, problems: list[str],
) -> Item:
    key = f"case:{row.case_id}"
    eid = row.episode_id
    case = rendered = None
    facets = {"status": row.status, "claims on case": _count(len(row.claims), 3)}
    if episode:
        facets["episode ended"] = episode.terminal or "open"
        try:
            state = episode.state(row.state_id or "")
            case = mining.build_case(episode, state, row.pin, spec, is_control=row.status == "control")
            rendered = exporter.render_input(case)
        except (LookupError, ValueError) as error:
            problems.append(f"{key} could not be rebuilt: {error}")
    view = ItemView(
        heading=str(episode.attrs.get("title") or row.case_id) if episode else str(row.case_id),
        input=rendered, links=(episode.url,) if episode and episode.url else (),
    )
    included = row.status in ("admitted", "control")
    return Item(
        key=key, kind="case", episode_id=eid, card=key, mined="in" if included else "out",
        mined_why="" if included else row.reason, can_include=included and rendered is not None,
        case=case, claim_keys=tuple(_claim_key(eid, c) for c in row.claims),
        facets=facets, view=view, words=_words(view),
    )


def _claim_item(
    key: str, claim: Claim, holders: list[Item], episode: Episode | None,
    threads_for_claim: list[tuple[Event, ...]], text_fields: set[str],
) -> Item:
    first = holders[0]
    eid = first.episode_id
    plain, optional = _claim_fields(claim)
    text_fields.update(plain)
    facets = {**plain, **optional, "cites": _count(len(claim.cites), 2)}
    if episode:
        facets.update(_evidence(threads_for_claim[0], episode.owner.id))
        facets["episode ended"] = first.facets["episode ended"]
    facets["claims on case"] = first.facets["claims on case"]
    if first.case and episode:
        facets["round"] = "first" if episode.state(first.case.state_id).ordinal == 0 else "later"
    texts = {k: v for k, v in claim.model_dump().items() if isinstance(v, str) and k not in ("id", "kind")}
    label = next(iter(plain.values()), claim.kind)
    view = ItemView(
        heading=label if len(label) > _CHOICE else f"{label} · {first.view.heading}", texts=texts,
        links=claim.evidence_urls,
        thread=tuple(_remark(e) for events in threads_for_claim for e in events),
    )
    included = any(h.mined == "in" for h in holders)
    return Item(
        key=key, kind="claim", episode_id=eid, card=first.key, holders=tuple(h.key for h in holders),
        mined="in" if included else "out", mined_why="" if included else first.mined_why,
        can_include=included, claim=claim, facets=facets, view=view, words=_words(view),
    )


def _draft_item(
    eid: str, draft: str, reason: str, count: int, family: list[Item], events: tuple[Event, ...],
    episode: Episode | None,
) -> Item:
    key = f"draft:{eid}/{draft}"
    card = next((case.key for case in family if case.mined == "in"), family[0].key if family else key)
    facets = _evidence(events, episode.owner.id) if episode else {}
    facets["miner reason"] = reason if count >= 3 else OTHER
    view = ItemView(
        heading=(events[0].body[:120] if events else "") or draft,
        thread=tuple(_remark(e) for e in events), links=tuple(e.url for e in events if e.url),
    )
    return Item(
        key=key, kind="draft", episode_id=eid, card=card, mined="out", mined_why=reason,
        can_include=False, facets=facets, view=view, words=_words(view),
    )


def build_pool(run_dir: Path, cache_dir: Path, rebuild: bool = False) -> Pool:
    """Ledger plus the offline episode cache -> items and facets. Never touches the network.

    Saves `<run>/workbench/pool.<fingerprint>.json` and returns the pool. `rebuild` imports again over a saved
    snapshot, for one that recorded problems.
    """
    stamp = fingerprint(run_dir)
    snapshot = run_dir / "workbench" / f"pool.{stamp}.json"
    if snapshot.exists() and not rebuild:
        return load_pool(run_dir, stamp)
    spec = load_spec(run_dir / "spec.lock.yaml")
    ids = json.loads((run_dir / "episodes.json").read_text())["ids"]
    lines = (run_dir / "ledger.jsonl").read_bytes().splitlines()
    rows = [LedgerRow.model_validate_json(line) for line in lines if line.strip()]
    funnel = Counter(episodes=len(ids))
    for row in rows:
        funnel[row.status] += 1
        if row.reason:
            funnel[row.reason] += 1
    episodes, threads, problems = _offline(rows, spec, cache_dir)
    exporter = make_exporter(spec.export)

    def evidence(eid: str, draft: str) -> tuple[Event, ...]:
        if (eid, draft) not in threads and eid in episodes:
            problems.append(f"{eid}: missing evidence thread {draft}")
        return threads.get((eid, draft), ())

    items: dict[str, Item] = {}
    cases = defaultdict(list)
    holders = defaultdict(list)
    claims = {}
    cited = set()
    dropped = {}
    for row in rows:
        eid = row.episode_id
        for drop in row.dropped:
            dropped.setdefault((eid, drop.draft), drop.reason)
        if not row.case_id:
            continue
        item = _case_item(row, episodes.get(eid), spec, exporter, problems)
        items[item.key] = item
        cases[eid].append(item)
        for claim in row.claims:
            name = _claim_key(eid, claim)
            claims.setdefault(name, claim)
            holders[name].append(item)
            cited.update((eid, d) for d in claim.cites)

    text_fields: set[str] = set()
    for key, claim in claims.items():
        eid = holders[key][0].episode_id
        events = [evidence(eid, d) for d in claim.cites]
        items[key] = _claim_item(key, claim, holders[key], episodes.get(eid), events, text_fields)
    # Numbered after the claims are built, so a claim's heading and words come from the example's own title.
    for case, (n, total) in _places(rows, episodes).items():
        if total > 1:
            view = items[f"case:{case}"].view
            view = view.model_copy(update={"heading": f"{view.heading} · example {n} of {total}"})
            items[f"case:{case}"] = items[f"case:{case}"].model_copy(update={"view": view})

    reasons = Counter(reason for pair, reason in dropped.items() if pair not in cited)
    for (eid, draft), reason in dropped.items():
        if (eid, draft) not in cited:
            item = _draft_item(eid, draft, reason, reasons[reason], cases[eid], evidence(eid, draft), episodes.get(eid))
            items[item.key] = item

    choices = spec.label.choices()
    facets = _bound(items, choices, text_fields - choices.keys())
    pool = Pool(fingerprint=stamp, spec=spec, items=items, facets=facets, funnel=dict(funnel), problems=tuple(problems))
    if fingerprint(run_dir) != stamp:
        raise ValueError("The run changed during import. Open it again after mining finishes.")
    write_atomic(snapshot, pool.model_dump_json())
    return pool


def load_pool(run_dir: Path, fingerprint: str) -> Pool:
    """Read a saved pool snapshot. Raises FileNotFoundError when there is none."""
    if not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
        raise FileNotFoundError("Invalid pool fingerprint")
    pool = Pool.model_validate_json((run_dir / "workbench" / f"pool.{fingerprint}.json").read_bytes())
    if pool.fingerprint != fingerprint:
        raise ValueError("Pool snapshot has the wrong fingerprint")
    return pool
