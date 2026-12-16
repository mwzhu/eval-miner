"""What the workbench says about a write is true of the disk."""

import errno
import os

import pytest

from evalminer.workbench import session
from evalminer.workbench.model import Change, Judgement
from evalminer.workbench.session import NotSaved, open_workbench

KEY = "claim:synth--1004/f-b30ed328ce65"
FIRST = Change(id="one", base=0, judgements=[Judgement(item=KEY, decision="out")])
SECOND = Change(id="two", base=1, judgements=[Judgement(item=KEY, decision="in", revises=1)])


def fail(*_):
    raise OSError(5, "Input/output error")


def seq_after_restart(run, cache):
    wb = open_workbench(run, "Dana", cache)
    try:
        return wb.seq
    finally:
        wb.close()


def test_a_first_change_whose_folder_sync_fails_is_not_in_the_log(findings_run, run_cache, monkeypatch):
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(os, "fsync", fail)
            with pytest.raises(NotSaved, match="The change was not saved"):
                wb.commit(FIRST)
    finally:
        wb.close()
    log = findings_run / "workbench/log.jsonl"
    assert (log.read_bytes() if log.exists() else b"") == b""
    assert seq_after_restart(findings_run, run_cache) == 0


def test_a_change_whose_log_sync_fails_is_taken_back_out_of_the_log(findings_run, run_cache, monkeypatch):
    wb = open_workbench(findings_run, "Dana", run_cache)
    log = findings_run / "workbench/log.jsonl"
    try:
        wb.commit(FIRST)
        saved = log.read_bytes()
        sync, calls = session._sync, []

        def fails_once(file):
            calls.append(file)
            if len(calls) == 1:
                fail()
            sync(file)

        with monkeypatch.context() as patch:
            patch.setattr(session, "_sync", fails_once)
            with pytest.raises(NotSaved, match="The change was not saved"):
                wb.commit(SECOND)
        with pytest.raises(RuntimeError, match="closed"):
            wb.commit(SECOND)
    finally:
        wb.close()
    assert log.read_bytes() == saved
    assert seq_after_restart(findings_run, run_cache) == 1


def test_a_change_that_cannot_be_taken_back_is_reported_as_unknown(findings_run, run_cache, monkeypatch):
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        wb.commit(FIRST)
        with monkeypatch.context() as patch:
            patch.setattr(session, "_sync", fail)
            with pytest.raises(NotSaved, match="may or may not have been saved.*start it again to see which"):
                wb.commit(SECOND)
    finally:
        wb.close()
    assert seq_after_restart(findings_run, run_cache) == 1


def test_a_hand_off_write_failure_is_a_problem_until_the_next_write_works(findings_run, run_cache, monkeypatch):
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(session, "write_atomic", fail)
            assert wb.commit(FIRST).seq == 1
        assert wb.state().problems == ("The hand-off files could not be written: [Errno 5] Input/output error",)
        assert not (findings_run / "workbench/handoff/HANDOFF.md").exists()
        assert wb.commit(SECOND).seq == 2
        assert wb.state().problems == ()
        assert "Dataset version 2" in (findings_run / "workbench/handoff/HANDOFF.md").read_text()
    finally:
        wb.close()


def test_a_change_that_cannot_be_cut_back_off_the_log_is_reported_as_unknown(findings_run, run_cache, monkeypatch):
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        wb.commit(FIRST)
        with monkeypatch.context() as patch:
            patch.setattr(session, "_sync", fail)
            patch.setattr(os, "ftruncate", fail)
            with pytest.raises(NotSaved, match="may or may not have been saved"):
                wb.commit(SECOND)
    finally:
        wb.close()
    assert seq_after_restart(findings_run, run_cache) == 2


def test_a_saved_change_whose_file_close_fails_is_saved_once(findings_run, run_cache, monkeypatch):
    def close_then_fail(file):
        file.close()
        fail()

    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(session, "_close", close_then_fail)
            assert wb.commit(FIRST).seq == 1
            assert wb.commit(FIRST).seq == 1
        assert wb.commit(SECOND).seq == 2
    finally:
        wb.close()
    assert seq_after_restart(findings_run, run_cache) == 2


def test_a_change_taken_back_is_not_saved_even_when_the_file_close_fails(findings_run, run_cache, monkeypatch):
    def close_then_fail(file):
        file.close()
        fail()

    sync, calls = session._sync, []

    def fails_once(file):
        calls.append(file)
        if len(calls) == 1:
            fail()
        sync(file)

    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(session, "_sync", fails_once)
            patch.setattr(session, "_close", close_then_fail)
            with pytest.raises(NotSaved, match="The change was not saved"):
                wb.commit(FIRST)
    finally:
        wb.close()
    assert seq_after_restart(findings_run, run_cache) == 0


def test_a_change_taken_back_is_not_saved_even_when_the_lock_cannot_be_closed(findings_run, run_cache, monkeypatch):
    sync, calls = session._sync, []

    def fails_once(file):
        calls.append(file)
        if len(calls) == 1:
            fail()
        sync(file)

    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(session, "_sync", fails_once)
            patch.setattr(session, "_close", fail)
            with pytest.raises(NotSaved, match="The change was not saved"):
                wb.commit(FIRST)
            with pytest.raises(RuntimeError, match="closed"):
                wb.commit(FIRST)
    finally:
        wb.close()
    assert seq_after_restart(findings_run, run_cache) == 0


def test_a_drive_flush_that_reports_an_error_is_not_taken_for_a_saved_change(findings_run, run_cache, monkeypatch):
    def flush(_fd, _command):
        raise OSError(errno.EIO, "Input/output error")

    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(session.fcntl, "F_FULLFSYNC", 51, raising=False)
            patch.setattr(session.fcntl, "fcntl", flush)
            with pytest.raises(NotSaved):
                wb.commit(FIRST)
    finally:
        wb.close()
    assert seq_after_restart(findings_run, run_cache) == 0


def test_a_drive_without_a_full_flush_still_saves_the_change(findings_run, run_cache, monkeypatch):
    def flush(_fd, _command):
        raise OSError(errno.ENOTSUP, "Operation not supported")

    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(session.fcntl, "F_FULLFSYNC", 51, raising=False)
            patch.setattr(session.fcntl, "fcntl", flush)
            assert wb.commit(FIRST).seq == 1
    finally:
        wb.close()
    assert seq_after_restart(findings_run, run_cache) == 1


def test_an_export_sent_with_a_change_that_is_not_saved_leaves_no_export_behind(findings_run, run_cache, monkeypatch):
    sync, calls = session._sync, []

    def fails_once(file):
        calls.append(file)
        if len(calls) == 1:
            fail()
        sync(file)

    exports = findings_run / "workbench/exports"
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(session, "_sync", fails_once)
            with pytest.raises(NotSaved, match="The change was not saved"):
                wb.commit(Change(id="one", base=0, export=True, judgements=[Judgement(item=KEY, decision="out")]))
    finally:
        wb.close()
    assert sorted(p.name for p in exports.iterdir()) == []
    assert seq_after_restart(findings_run, run_cache) == 0
    assert sorted(p.name for p in exports.iterdir()) == []


def test_an_export_that_is_not_saved_does_not_take_an_earlier_export_of_that_version_with_it(findings_run, run_cache, monkeypatch):
    sync, calls = session._sync, []

    def fails_once(file):
        calls.append(file)
        if len(calls) == 1:
            fail()
        sync(file)

    exports = findings_run / "workbench/exports"
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        wb.commit(Change(id="export", base=0, export=True))
        before = {p.name: p.read_bytes() for p in exports.rglob("*") if p.is_file()}
        with monkeypatch.context() as patch:
            patch.setattr(session, "_sync", fails_once)
            with pytest.raises(NotSaved, match="The change was not saved"):
                wb.commit(Change(id="again", base=1, export=True))
        assert {p.name: p.read_bytes() for p in exports.rglob("*") if p.is_file()} == before
    finally:
        wb.close()
    assert seq_after_restart(findings_run, run_cache) == 1


def test_start_up_removes_an_export_the_log_does_not_hold(findings_run, run_cache):
    exports = findings_run / "workbench/exports"
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        wb.commit(Change(id="export", base=0, export=True))
    finally:
        wb.close()
    (exports / "v7").mkdir()
    (exports / "v7/cases.yaml").write_text("[]")
    (exports / "v7.json").write_text("{}")
    (exports / "notes").mkdir()
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        assert wb.state().problems == ()
    finally:
        wb.close()
    assert sorted(p.name for p in exports.iterdir()) == ["notes", "v0", "v0.json"]
