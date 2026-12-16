import json
import shlex
from pathlib import Path

import pytest
import yaml

from evalminer.spec import load_spec
from evalminer.workbench import session
from evalminer.workbench.model import Change, Judgement, Request
from evalminer.workbench.session import NotSaved, open_workbench


def test_export_omits_empty_and_waiting_and_preserves_run(findings_run, run_cache):
    run = findings_run
    before = {p: p.read_bytes() for p in run.rglob("*") if p.is_file()}
    wb = open_workbench(run, "Dana", run_cache)
    key = "claim:synth--1004/f-b30ed328ce65"
    draft = wb.browse(kind="draft").rows[0].key
    change = Change(id="export", base=0, export=True, judgements=[
        Judgement(item=key, decision="out"), Judgement(item=draft, decision="in", text="Please label this.")
    ])
    try:
        receipt = wb.commit(change)
        assert receipt.version == 1 and receipt.health.waiting == 1
        assert (receipt.export.cases, receipt.export.claims, receipt.export.listed) == (22, 25, 25)
        target = run / "workbench/exports/v1/cases.yaml"
        assert receipt.export.files == {"cases.yaml": str(target)}
        original = yaml.safe_load((run / "out/cases.yaml").read_text())
        assert yaml.safe_load(target.read_text()) == [r for r in original if r["id"] != "synth--1004--e4s0"]
        assert len(wb.handoff().rulings) == 1
        assert wb.handoff().rulings[0].item == draft
        assert all(path.read_bytes() == data for path, data in before.items())
        wb.commit(Change(id="undo", base=1, judgements=[Judgement(item=draft, decision="out", revises=1)]))
        assert not wb.handoff().rulings
        assert "Please label this." not in (run / "workbench/handoff/HANDOFF.md").read_text()
    finally:
        wb.close()
    wb = open_workbench(run, "Dana", run_cache)
    try:
        assert wb.commit(change) == receipt and wb.seq == 2
    finally:
        wb.close()


def test_export_counts_a_shared_claim_once_and_lists_it_twice(findings_run, run_cache):
    ledger = findings_run / "ledger.jsonl"
    rows = [json.loads(line) for line in ledger.read_text().splitlines()]
    row = next(r for r in rows if r["status"] == "admitted" and len(r["claims"]) == 1)
    state = row["state_id"][:-1] + "1"
    rows.append(dict(row, state_id=state, case_id=f"{row['episode_id']}--{state}"))
    ledger.write_text("".join(json.dumps(r) + "\n" for r in rows))
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        receipt = wb.commit(Change(id="export", base=0, export=True))
        assert (receipt.health.cases_in, receipt.health.claims_in) == (24, 26)
        assert (receipt.export.cases, receipt.export.claims, receipt.export.listed) == (24, 26, 27)
        written = yaml.safe_load(Path(receipt.export.files["cases.yaml"]).read_text())
        assert len(written) == 24
        assert sum(len(row["expect"]) for row in written if row["expect"] != "no findings") == 27
    finally:
        wb.close()


def test_consumer_sees_edited_verdict(verdict_run):
    wb = open_workbench(verdict_run, "Dana", verdict_run.parent / "cache")
    try:
        claim = next(r for r in wb.browse(kind="claim").rows if r.facets["value"] == "approve")
        edit = Judgement(item=claim.key, decision="in", edits={"value": "request_changes"})
        result = wb.commit(Change(id="edit", base=0, judgements=[edit], export=True))
        rows = yaml.safe_load(Path(result.export.files["cases.yaml"]).read_text())
        assert len(rows) == 27
        assert next(r["expect"] for r in rows if "case:" + r["id"] == claim.card) == "request_changes"
        assert wb.card(claim.key).parts[1].fields == {"value": "request_changes"}
    finally:
        wb.close()


def test_handoff_patches_actor_and_preserves_notes(findings_run, run_cache):
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        draft = wb.browse(kind="draft").rows[0].key
        requests = [Request(id="a", kind="actor", actor="reviewbot", actor_kind="system"),
                    Request(id="b", kind="note", about=draft, text="more controls\nplease")]
        j = Judgement(item=draft, decision="in", text="needs another look")
        wb.commit(Change(id="send-back", base=0, judgements=[j], requests=requests))
        handoff = wb.handoff()
        assert handoff.notes == ("more controls\nplease",)
        spec = load_spec(Path(handoff.spec_next))
        assert spec.version == 2 and spec.actors == {"ci-runner": "system", "reviewbot": "system"}
        assert load_spec(findings_run / "spec.lock.yaml").actors == {"ci-runner": "system"}
        assert shlex.split(handoff.command) == [
            "evalminer", "run", handoff.spec_next, "--run-dir", str(findings_run.resolve()), "--cache", str(run_cache)
        ]
        report = (findings_run / "workbench/handoff/HANDOFF.md").read_text()
        assert all(s in report for s in ("more controls\nplease", "needs another look", draft,
                                         handoff.rulings[0].mined_why, "raised by is", handoff.command))
    finally:
        wb.close()


def json_consumer(run):
    """Switch the run to the exporter that writes three files."""
    lock = run / "spec.lock.yaml"
    spec = yaml.safe_load(lock.read_text())
    spec["export"] = {"kind": "infra_review", "options": {
        "input_template": "Review {episode_id}", "areas": ["test"], "context_tier": "test",
        "readiness": "test", "control_source_label": "synthetic",
    }}
    lock.write_text(yaml.safe_dump(spec))
    ledger = run / "ledger.jsonl"
    rows = [json.loads(line) for line in ledger.read_text().splitlines()]
    for row in rows:
        if row["case_id"]:
            row["pin"] = {"repo": "synthetic/test", "head_sha": "a" * 40, "base_sha": "b" * 40}
    ledger.write_text("".join(json.dumps(row) + "\n" for row in rows))


def test_an_export_folder_with_a_missing_or_altered_file_is_written_again(findings_run, run_cache):
    json_consumer(findings_run)
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        made = wb.commit(Change(id="export", base=0, export=True)).export
        original = {name: Path(path).read_bytes() for name, path in made.files.items()}
        assert sorted(original) == ["cases.jsonl", "labels.json", "manifest.json"]

        Path(made.files["labels.json"]).unlink()
        again = wb.commit(Change(id="again", base=1, export=True)).export
        assert again.files == made.files
        assert {name: Path(path).read_bytes() for name, path in again.files.items()} == original

        altered = bytearray(original["cases.jsonl"])
        altered[len(altered) // 2] ^= 1
        Path(made.files["cases.jsonl"]).write_bytes(altered)
        third = wb.commit(Change(id="third", base=2, export=True)).export
        assert {name: Path(path).read_bytes() for name, path in third.files.items()} == original

        record = Path(made.dir + ".json")
        without_hashes = {k: v for k, v in json.loads(record.read_text()).items() if k in ("digest", "export")}
        assert without_hashes["digest"] == wb.digest
        record.write_text(json.dumps(without_hashes, sort_keys=True))
        Path(made.files["cases.jsonl"]).write_bytes(altered)
        fourth = wb.commit(Change(id="fourth", base=3, export=True)).export
        assert {name: Path(path).read_bytes() for name, path in fourth.files.items()} == original
    finally:
        wb.close()


def test_manifest_and_edited_targets_for_json_consumer(findings_run, run_cache):
    json_consumer(findings_run)
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        edit = Judgement(item="claim:synth--1004/f-b30ed328ce65", decision="in", edits={"severity": "low"})
        receipt = wb.commit(Change(id="publish", base=0, export=True, judgements=[edit]))
        files = receipt.export.files
        assert set(files) == {"manifest.json", "labels.json", "cases.jsonl"}
        assert len(Path(files["cases.jsonl"]).read_text().splitlines()) == 23
        manifest = json.loads(Path(files["manifest.json"]).read_text())
        assert manifest["digest"] == wb.digest and manifest["workbench_version"] == 1
        assert manifest["counts"]["targets"] == 26
        labels = json.loads(Path(files["labels.json"]).read_text())["cases"]
        target = next(r["targets"][0] for r in labels if r["case_id"] == "synth--1004--e4s0")
        assert target["severity"] == "low"
    finally:
        wb.close()


def test_an_intact_export_is_reused_and_a_retry_repairs_a_broken_one(findings_run, run_cache):
    json_consumer(findings_run)
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        first = Change(id="export", base=0, export=True)
        made = wb.commit(first).export
        labels = Path(made.files["labels.json"])
        original, inode = labels.read_bytes(), labels.stat().st_ino
        wb.commit(Change(id="again", base=1, export=True))
        assert labels.stat().st_ino == inode
        labels.unlink()
        assert wb.commit(first).export.files == made.files
        assert labels.read_bytes() == original
    finally:
        wb.close()


def test_an_export_after_only_the_spec_version_changed_carries_the_new_version(findings_run, run_cache):
    json_consumer(findings_run)
    lock = findings_run / "spec.lock.yaml"
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        made = wb.commit(Change(id="export", base=0, export=True)).export
        before = json.loads(Path(made.files["manifest.json"]).read_text())["spec_version"]
    finally:
        wb.close()
    spec = yaml.safe_load(lock.read_text())
    spec["version"] = before + 1
    lock.write_text(yaml.safe_dump(spec, sort_keys=False))
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        wb.commit(Change(id="rebase", base=1, rebase=wb.state().rebase.rebase))
        again = wb.commit(Change(id="again", base=2, export=True))
        assert (again.version, again.export.dir) == (0, made.dir)
        assert json.loads(Path(again.export.files["manifest.json"]).read_text())["spec_version"] == before + 1
    finally:
        wb.close()


def next_spec_version(run):
    lock = run / "spec.lock.yaml"
    spec = yaml.safe_load(lock.read_text())
    spec["version"] += 1
    lock.write_text(yaml.safe_dump(spec, sort_keys=False))
    return spec["version"]


def test_an_older_export_of_a_version_does_not_replace_a_newer_one(findings_run, run_cache):
    json_consumer(findings_run)
    first = Change(id="export", base=0, export=True)
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        manifest = Path(wb.commit(first).export.files["manifest.json"])
    finally:
        wb.close()
    newer = next_spec_version(findings_run)
    for _ in range(2):
        wb = open_workbench(findings_run, "Dana", run_cache)
        try:
            if wb.seq == 1:
                wb.commit(Change(id="rebase", base=1, rebase=wb.state().rebase.rebase))
                wb.commit(Change(id="again", base=2, export=True))
            assert json.loads(manifest.read_text())["spec_version"] == newer
            wb.preview(first)
            assert json.loads(manifest.read_text())["spec_version"] == newer
            assert wb.commit(first).export.dir == str(manifest.parent)
            assert json.loads(manifest.read_text())["spec_version"] == newer
        finally:
            wb.close()
        assert json.loads(manifest.read_text())["spec_version"] == newer


def test_a_preview_of_a_used_export_writes_nothing(findings_run, run_cache):
    json_consumer(findings_run)
    change = Change(id="export", base=0, export=True)
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        labels = Path(wb.commit(change).export.files["labels.json"])
    finally:
        wb.close()
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        labels.unlink()
        wb.preview(change)
        assert not labels.exists()
        wb.commit(change)
        assert labels.exists()
    finally:
        wb.close()


def test_an_export_that_lost_a_file_before_it_was_published_is_not_kept(findings_run, run_cache, monkeypatch):
    json_consumer(findings_run)
    make = session.make_exporter

    class Loses:
        def __init__(self, export):
            self.real = make(export)

        def write(self, admitted, out_dir, run_info):
            files = self.real.write(admitted, out_dir, run_info)
            (out_dir / "labels.json").unlink()
            return files

    exports = findings_run / "workbench/exports"
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(session, "make_exporter", Loses)
            with pytest.raises(NotSaved, match="nothing was saved"):
                wb.commit(Change(id="export", base=0, export=True))
        assert sorted(p.name for p in exports.iterdir()) == []
        made = wb.commit(Change(id="export", base=0, export=True)).export
        assert sorted(made.files) == ["cases.jsonl", "labels.json", "manifest.json"]
    finally:
        wb.close()


def test_an_export_whose_record_cannot_be_written_is_not_certified(findings_run, run_cache, monkeypatch):
    json_consumer(findings_run)
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        made = wb.commit(Change(id="export", base=0, export=True)).export
    finally:
        wb.close()
    record = Path(made.dir + ".json")
    newer = next_spec_version(findings_run)
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        wb.commit(Change(id="rebase", base=1, rebase=wb.state().rebase.rebase))

        def fail(*_):
            raise OSError(28, "No space left on device")

        with monkeypatch.context() as patch:
            patch.setattr(session, "write_atomic", fail)
            with pytest.raises(NotSaved, match="nothing was saved"):
                wb.commit(Change(id="again", base=2, export=True))
        assert not record.exists()
        again = wb.commit(Change(id="again", base=2, export=True)).export
        assert json.loads(Path(again.files["manifest.json"]).read_text())["spec_version"] == newer
        assert record.exists()
    finally:
        wb.close()
