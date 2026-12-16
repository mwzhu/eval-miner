import hashlib
import subprocess
import sys

import pytest

from evalminer.workbench.model import Change, Entry, Judgement, Refused
from evalminer.workbench.session import open_workbench


def test_replay_torn_log_stale_and_duplicate(findings_run, run_cache):
    wb = open_workbench(findings_run, "Dana", run_cache)
    key = "claim:synth--1004/f-b30ed328ce65"
    change = Change(id="keep-out", base=0, judgements=[Judgement(item=key, decision="out", text="drop this")])
    first = wb.commit(change)
    assert first.seq == first.version == 1 and first.suggestions
    assert wb.commit(change) == first
    stale = Change(id="stale", base=0, export=True)
    assert wb.preview(stale).refused.reason == "stale"
    with pytest.raises(Refused) as error:
        wb.commit(stale)
    assert error.value.refusal.reason == "stale"
    proposal = first.suggestions[0].change
    preview = wb.preview(proposal)
    second = wb.commit(proposal)
    assert second.diff == preview == wb.diff(1, 2)
    assert wb.version == 2 and wb.seq == 2
    assert [(v.version, v.seq) for v in wb.versions()] == [(0, 0), (1, 1), (2, 2)]
    assert wb.browse(version=0, kind="claim", decision="in").total == 26
    assert wb.browse(version=1, kind="claim", decision="in").total == 25
    snapshot = wb.seq, wb.version, wb.digest, wb.batch(), wb.versions()
    wb.close()
    with pytest.raises(RuntimeError, match="closed"):
        wb.commit(change)
    log = findings_run / "workbench/log.jsonl"
    original = log.read_bytes()
    a, b = original.splitlines(keepends=True)
    assert Entry.model_validate_json(a).prev == ""
    assert Entry.model_validate_json(b).prev == hashlib.sha256(a).hexdigest()
    with log.open("ab") as out:
        out.write(b'{"seq": 3')
    wb = open_workbench(findings_run, "Quinn", run_cache)
    try:
        assert (wb.seq, wb.version, wb.digest, wb.batch(), wb.versions()) == snapshot
        assert wb.commit(change) == first
        assert wb.commit(proposal) == second
        assert wb.state().reviewer == "Quinn" and "log.torn" in wb.state().problems[0]
        assert log.with_suffix(".torn").read_bytes() == b'{"seq": 3\n'
        assert log.read_bytes() == original
        assert wb.card(key).parts[1].judged.reviewer == "Dana"
    finally:
        wb.close()


def test_lock_is_interprocess_and_released(findings_run, run_cache):
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        cmd = """
import sys
from pathlib import Path
from evalminer.workbench.session import open_workbench
open_workbench(Path(sys.argv[1]), 'Quinn', Path(sys.argv[2]))
"""
        result = subprocess.run([sys.executable, "-c", cmd, str(findings_run), str(run_cache)],
                                capture_output=True, text=True, timeout=10)
        assert result.returncode != 0 and "already holds the lock" in result.stderr
    finally:
        wb.close()
    open_workbench(findings_run, "Quinn", run_cache).close()


def test_refused_log_line_stops_boot(findings_run, run_cache):
    wb = open_workbench(findings_run, "Dana", run_cache)
    key = wb.batch().cards[-1].key
    wb.commit(Change(id="pin", base=0, judgements=[Judgement(item=key, decision="in")]))
    wb.close()
    path = findings_run / "workbench/log.jsonl"
    path.write_bytes(path.read_bytes().replace(b'"base":0', b'"base":5'))
    with pytest.raises(ValueError, match="seq 1"):
        open_workbench(findings_run, "Dana", run_cache)


def test_lanes_and_immutable_version_zero(findings_run, run_cache):
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        batch = wb.batch()
        spot = batch.cards[3]
        draft = next(p for p in batch.cards[-1].parts if p.kind == "draft")
        calls = [Judgement(item=p.key, decision="in") for p in spot.parts if p.kind != "draft"]
        calls.append(Judgement(item=draft.key, decision="in"))
        receipt = wb.commit(Change(id="many", base=0, judgements=calls))
        assert receipt.version == 0 and receipt.seq == 1
        assert receipt.health.missed.yes == receipt.health.spot.yes == 1
        assert wb.browse(version=0, by="judgement").total == 0
        assert wb.browse(by="judgement").total == len(calls)
    finally:
        wb.close()
