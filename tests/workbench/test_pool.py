import ast
import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest
import yaml

from evalminer.sources import make_source
from evalminer.spec import PluginRef
from evalminer.workbench import pool as importer
from evalminer.workbench.pool import build_pool, fingerprint, load_pool


def test_snapshot_population_and_input(findings_run, run_cache):
    run = findings_run
    digest = hashlib.sha256(b"pool-format-4\n" + b"".join((run / name).read_bytes() for name in (
        "spec.lock.yaml", "episodes.json", "ledger.jsonl"
    ))).hexdigest()
    assert digest == fingerprint(run)
    with pytest.raises(FileNotFoundError):
        load_pool(run, digest)
    pool = build_pool(run, run_cache)
    assert pool == load_pool(run, digest)
    assert not pool.problems
    assert pool.funnel["episodes"] == 48
    assert pool.funnel["control candidate not selected"] == 7
    assert Counter(i.kind for i in pool.items.values()) == {"case": 25, "claim": 26, "draft": 31}
    rejected = [i for i in pool.items.values() if i.case and i.mined == "out"]
    assert len(rejected) == 2
    assert all(not i.can_include and i.mined_why == "verify: no claim supported" for i in rejected)
    expected = {r["id"]: r["input"] for r in yaml.safe_load((run / "out/cases.yaml").read_text())}
    assert {i.case.id: i.view.input for i in pool.items.values() if i.case and i.mined == "in"} == expected
    first = pool.items["claim:synth--1004/f-b30ed328ce65"]
    assert first.holders == (first.card,) == ("case:synth--1004--e4s0",)
    assert first.facets["raised by"] == "person"
    assert first.facets["file type"] == "sh"
    assert first.facets["corrected_by set"] == "no"
    assert first.view.thread[1].body == "Good catch, fixing in the next push."
    assert "errexit" in first.words and sorted(set(first.words)) == list(first.words)
    assert {f.name for f in pool.facets["claim"] if f.editable} == {"category", "severity"}
    assert all(2 <= len(f.values) <= 12 for group in pool.facets.values() for f in group)


def test_shared_claim_and_repeated_drop(findings_run, run_cache):
    ledger = findings_run / "ledger.jsonl"
    rows = [json.loads(line) for line in ledger.read_text().splitlines()]
    row = next(r for r in rows if r["claims"] and r["dropped"])
    eid = row["episode_id"]
    row["dropped"].append({"draft": row["claims"][0]["cites"][0], "reason": "already cited"})
    state = row["state_id"][:-1] + "1"
    rows.append(dict(row, state_id=state, case_id=f"{eid}--{state}", status="rejected", reason="gate"))
    ledger.write_text("".join(json.dumps(r) + "\n" for r in rows))
    pool = build_pool(findings_run, run_cache)
    item = pool.items[f"claim:{eid}/{row['claims'][0]['id']}"]
    assert item.holders == ("case:" + row["case_id"], f"case:{eid}--{state}")
    assert item.mined == "in" and item.card == item.holders[0]
    assert pool.items[f"draft:{eid}/{row['dropped'][0]['draft']}"].card == item.card
    assert sum(i.kind == "draft" for i in pool.items.values()) == 31
    assert pool.items[item.holders[1]].case.pin == row["pin"]


def test_two_examples_of_one_episode_are_numbered(findings_run, run_cache):
    ledger = findings_run / "ledger.jsonl"
    rows = [json.loads(line) for line in ledger.read_text().splitlines()]
    row = next(r for r in rows if r["status"] == "admitted")
    state = row["state_id"][:-1] + "1"
    rows.append(dict(row, state_id=state, case_id=f"{row['episode_id']}--{state}"))
    ledger.write_text("".join(json.dumps(r) + "\n" for r in rows))
    pool = build_pool(findings_run, run_cache)
    first, second = pool.items["case:" + row["case_id"]], pool.items[f"case:{row['episode_id']}--{state}"]
    title = first.view.heading.removesuffix(" · example 1 of 2")
    assert (first.view.heading, second.view.heading) == (f"{title} · example 1 of 2", f"{title} · example 2 of 2")
    assert title and "example" not in title and "example" not in first.words
    claim, = (pool.items[key] for key in first.claim_keys)
    assert claim.view.heading == f"Deploy continues after failed migration · {title}"
    assert [i.key for i in pool.items.values() if i.kind == "claim" and "example" in i.words] == []
    alone = next(i for i in pool.items.values() if i.kind == "case" and i.episode_id != row["episode_id"])
    assert "example" not in alone.view.heading


def test_cache_miss_is_offline_and_reported(findings_run, run_cache):
    ref = PluginRef(kind="github_pulls", options={
        "repo": "synthetic/check", "created_between": ["2025-01-01T00:00:00Z", "2025-02-01T00:00:00Z"]
    })
    source = make_source(ref, run_cache, offline=True)
    with pytest.raises(FileNotFoundError, match="offline cache miss"):
        source.load("synthetic--check--1")
    assert not (run_cache / "github").exists()
    (findings_run.parent / "episodes.jsonl").unlink()
    pool = build_pool(findings_run, run_cache)
    assert any("synth--1004" in problem and "offline" in problem for problem in pool.problems)
    assert pool.items["case:synth--1004--e4s0"].view.input is None


def test_verdict_facets_and_no_workflow_literals(verdict_run):
    pool = build_pool(verdict_run, verdict_run.parent / "cache")
    assert sum(i.kind == "claim" for i in pool.items.values()) == 27
    assert {f.name for f in pool.facets["claim"] if f.editable} == {"value"}
    for path in Path(importer.__file__).parent.glob("*.py"):
        literals = {n.value for n in ast.walk(ast.parse(path.read_text())) if isinstance(n, ast.Constant)}
        assert not literals.intersection({"severity", "category", "statement"}), path


def test_unknown_state_draft_keeps_evidence_and_snapshot_survives_missing_source(findings_run, run_cache):
    source = findings_run.parent / "episodes.jsonl"
    episodes = [json.loads(line) for line in source.read_text().splitlines()]
    path = findings_run / "ledger.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    row = next(r for r in rows if r["dropped"] and not r["case_id"])
    dropped = row["dropped"][0]
    dropped["reason"] = "raised on an unknown state"
    episode = next(e for e in episodes if e["id"] == row["episode_id"])
    opener = next(e for e in episode["events"] if e["thread"] == dropped["draft"])
    opener["subject"] = None
    opener["attrs"]["diff_hunk"] = "+ changed"
    source.write_text("".join(json.dumps(e) + "\n" for e in episodes))
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    pool = build_pool(findings_run, run_cache)
    key = f"draft:{row['episode_id']}/{dropped['draft']}"
    item = pool.items[key]
    assert item.card == key and item.mined == "out" and not item.can_include
    assert item.mined_why == "raised on an unknown state"
    assert item.view.thread[0].body == opener["body"]
    assert item.view.thread[0].hunk == "+ changed"
    source.unlink()
    assert build_pool(findings_run, run_cache) == pool
