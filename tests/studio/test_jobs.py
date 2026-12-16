"""Jobs: one at a time, state read from files, restart from cached replies, cancel, and bounded model calls."""

from __future__ import annotations

import os
import sys
import threading
import time

import pytest

from evalminer.llm import Ask, Failed, Oracle
from evalminer.store import Store
from evalminer.studio import jobs
from evalminer.studio.asks import PlanReply
from evalminer.studio.model import JobRequest, NewProject, Offer, StudioView, Upload
from evalminer.studio.project import open_studio
from tests.studio.conftest import PLAN, answers, call, calls, fake, fake_edited, judge, new_set, run_job, wait


def setup_project(studio, count: int):
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    project.set_plan(PLAN.model_copy(update={"count": count}))
    return project


def until(done, seconds: float = 20.0) -> None:
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "the condition never held"
        time.sleep(0.01)


def started(log) -> list[str]:
    return [c["purpose"] for c in calls(log) if c["event"] == "start"]


def test_one_job_runs_per_project_and_the_page_is_answered_while_it_runs(opening, tmp_path):
    log = tmp_path / "calls.jsonl"
    studio = opening(fake(sleep=300, log=log))
    project = setup_project(studio, 16)
    jobs = f"/p/{project.id}/api/studio/jobs"

    status, body, _ = call(studio, "POST", jobs, JobRequest(id="one", kind="generate"))
    assert (status, body["job"]["id"], body["job"]["state"]) == (202, "one", "running")
    status, body, _ = call(studio, "POST", jobs, JobRequest(id="two", kind="generate"))
    assert (status, body) == (409, {"say": "The model is still working on the last request. Wait for it, or stop it."})
    status, body, _ = call(studio, "POST", jobs, JobRequest(id="one", kind="generate"))
    assert (status, body["job"]["id"], body["job"]["state"]) == (202, "one", "running")
    status, body, _ = call(studio, "GET", f"/p/{project.id}/api/studio")
    polled = StudioView.model_validate(body).job
    assert (status, polled.state, [(step.say, step.of) for step in polled.steps]) == (
        200, "running", [("Writing examples", 16), ("Checking answers", 16), ("Looking for repeated facts", 16)])

    view = wait(project)
    assert (view.job.state, view.job.say, view.job.written, view.job.left_out) == ("ready", "16 of 16 written.", 15, 1)
    assert sorted(started(log)) == ["studio.same", "studio.verify", "studio.verify", "studio.write", "studio.write"]
    writes = [c for c in calls(log) if c["purpose"] == "studio.write"]
    assert max(c["at"] for c in writes if c["event"] == "start") < min(c["at"] for c in writes if c["event"] == "end")


def test_an_interrupted_job_says_so_after_a_restart_and_its_rerun_calls_only_what_is_missing(opening, tmp_path):
    log = tmp_path / "calls.jsonl"
    first = opening(fake(sleep=250, log=log))
    project = setup_project(first, 8)
    project.start(JobRequest(id="gen", kind="generate"))
    until(lambda: sorted(started(log)) == ["studio.same", "studio.verify", "studio.write"])
    first.close()

    project = opening(fake(log=log)).project(project.id)
    view = project.view()
    assert (view.project.stage, view.job.state) == ("setup", "interrupted")
    assert view.job.say == "The app stopped while this was running. Run it again: finished model calls are kept."
    project.start(JobRequest(id="gen", kind="generate"))
    view = wait(project)

    assert (view.job.state, view.job.written, view.job.left_out) == ("ready", 7, 1)
    assert sorted(started(log)) == ["studio.same", "studio.same", "studio.verify", "studio.verify", "studio.write"]
    assert sorted(c["purpose"] for c in calls(log) if c["event"] == "end") == ["studio.same", "studio.verify", "studio.write"]
    project.offer(Offer(job="gen"))
    other = open_studio(tmp_path / "other", "dana", fake())
    try:
        whole = setup_project(other, 8)
        whole.start(JobRequest(id="gen", kind="generate"))
        wait(whole)
        whole.offer(Offer(job="gen"))
        assert [row.key for row in answers(project)] == [row.key for row in answers(whole)]
    finally:
        other.close()


def test_a_cancelled_job_leaves_no_draft_and_the_same_id_runs_it_again(opening, home):
    studio = opening(fake(sleep=300))
    project = new_set(studio)
    judge(project, answers(project, decision="in")[1].key, "out", "fix: a tarn is a lake tile")
    engine_log = home / "projects" / project.id / "workbench" / "log.jsonl"
    before = engine_log.read_bytes()
    base = f"/p/{project.id}/api/studio"

    project.start(JobRequest(id="notes", kind="revise"))
    status, body, _ = call(studio, "POST", f"{base}/jobs/notes/cancel")
    assert (status, body["job"]["state"], body["job"]["say"]) == (200, "cancelled", "Stopped. Nothing was changed.")
    assert call(studio, "POST", f"{base}/proposal", Offer(job="notes"))[:2] == (
        409, {"say": "That job has no finished result to show. Wait for it, or start it again."})
    assert call(studio, "POST", f"{base}/jobs/nope/cancel")[:2] == (404, {"say": "Job not found."})
    assert engine_log.read_bytes() == before

    project.start(JobRequest(id="notes", kind="revise"))
    view = wait(project)
    assert (view.job.state, view.job.say) == ("ready", "1 note read: 1 rewrite, 0 lessons, 0 new examples, 0 not acted on.")
    assert engine_log.read_bytes() == before


def test_a_discarded_job_that_runs_again_has_no_draft_to_offer_until_the_new_one_is_ready(opening):
    """The first run leaves both examples out, because the answer check is down. The second run is slow and works."""
    first = opening(fake("broken", only="studio.verify"))
    project = setup_project(first, 2)
    project.start(JobRequest(id="gen", kind="generate"))
    discarded = wait(project)
    project.offer(Offer(job="gen", parts=()))
    first.close()

    studio = opening(fake(sleep=400))
    project = studio.project(project.id)
    project.start(JobRequest(id="gen", kind="generate"))
    status, body, _ = call(studio, "POST", f"/p/{project.id}/api/studio/proposal", Offer(job="gen"))
    during = project.view()
    after = wait(project)

    assert (discarded.job.state, discarded.job.written, discarded.job.left_out) == ("ready", 0, 2)
    assert (status, body) == (409, {"say": "That job has no finished result to show. Wait for it, or start it again."})
    assert (during.job.state, during.project.stage) == ("running", "setup")
    assert (after.job.state, after.job.written, after.project.stage) == ("ready", 2, "setup")
    assert project.offer(Offer(job="gen")).project.examples == 2


def test_a_job_whose_calls_all_fail_says_what_failed_and_runs_again_with_a_working_model(opening):
    first = opening(fake("broken"))
    project = setup_project(first, 8)
    project.start(JobRequest(id="gen", kind="generate"))

    view = wait(project)
    assert (view.job.state, view.project.stage) == ("failed", "setup")
    assert view.job.error == ("No example was written. One call to the model failed: command exited 1: "
                              "the model is down. Run it again.")
    first.close()

    project = opening().project(project.id)
    assert project.view().job.state == "failed"
    project.start(JobRequest(id="gen", kind="generate"))
    assert wait(project).job.state == "ready"


def test_a_failed_batch_does_not_fail_the_job(opening, tmp_path):
    """Slots 1-8 and 9-12 are two batches. The second always fails; slot 7 of the first is left out by the answer check."""
    model = tmp_path / "half_down.py"
    model.write_text(f"""import json, subprocess, sys
raw = sys.stdin.read()
request = json.loads(raw)
if request["purpose"] == "studio.write" and "=== SLOT 9\\n" in request["prompt"]:
    sys.stderr.write("the model is down for slot 9\\n")
    sys.exit(1)
sys.stdout.write(subprocess.run({fake().split()!r}, input=raw, capture_output=True, text=True, check=True).stdout)
""")
    studio = opening(f"{sys.executable} {model}")
    project = setup_project(studio, 12)
    project.start(JobRequest(id="gen", kind="generate"))

    view = wait(project)

    assert (view.job.state, view.job.written, view.job.left_out, view.job.failed_asks) == ("ready", 7, 1, 1)
    assert view.job.say == "8 of 12 written. One call to the model failed: command exited 1: the model is down for slot 9."


def test_a_model_call_is_cut_off_at_its_time_limit(tmp_path):
    log = tmp_path / "calls.jsonl"
    oracle = Oracle(tmp_path / "run", backend="exec", cmd=fake(sleep=20000, log=log), store=Store(tmp_path / "cache"),
                    timeout=0.2, max_output=1_000_000)
    began = time.monotonic()

    outcome = oracle.ask([Ask("studio.plan", "a prompt", PlanReply)])[0]

    assert isinstance(outcome, Failed)
    assert outcome.reason == "command timed out after 0.2s"
    assert time.monotonic() - began < 10
    pids = [c["pid"] for c in calls(log)]
    assert len(pids) == 3
    for pid in pids:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_a_reply_over_one_megabyte_is_refused_and_not_cached(tmp_path):
    store = Store(tmp_path / "cache")
    oracle = Oracle(tmp_path / "run", backend="exec", cmd=fake("huge"), store=store, timeout=30, max_output=1_000_000)
    ask = Ask("studio.plan", "a prompt", PlanReply)

    outcome = oracle.ask([ask])[0]

    assert isinstance(outcome, Failed)
    assert outcome.reason == "the reply is over 1000000 bytes"
    assert store.get("llm", ask.key) is None


def test_a_command_that_ends_just_before_it_is_stopped_still_reports_the_limit(tmp_path, monkeypatch):
    """macOS answers EPERM when the group to kill holds only a process that already ended."""
    kill = os.killpg

    def already_gone(group: int, signal: int) -> None:
        kill(group, signal)
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr("evalminer.llm.os.killpg", already_gone)
    oracle = Oracle(tmp_path / "run", backend="exec", cmd=fake("huge"), store=Store(tmp_path / "cache"), timeout=30,
                    max_output=1_000_000)

    outcome = oracle.ask([Ask("studio.plan", "a prompt", PlanReply)])[0]

    assert isinstance(outcome, Failed)
    assert outcome.reason == "the reply is over 1000000 bytes"


def test_a_job_reports_a_call_that_ran_over_the_limit_and_a_reply_that_is_too_large(opening, home):
    slow = opening(fake(sleep=20000), limit=0.2)
    project = slow.project(slow.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    project.start(JobRequest(id="slow", kind="plan"))
    view = wait(project)
    assert (view.job.state, view.plan) == ("failed", None)
    assert view.job.error == ("The model gave no usable plan: command timed out after 0.2s. Run it again, or write "
                              "the plan yourself.")
    slow.close()

    project = opening(fake("huge")).project(project.id)
    project.start(JobRequest(id="large", kind="plan"))
    view = wait(project)
    assert view.job.error == ("The model gave no usable plan: the reply is over 1000000 bytes. Run it again, or write "
                              "the plan yourself.")


def test_a_plan_job_puts_its_plan_on_the_page_and_keeps_the_count_the_expert_chose(opening):
    studio = opening()
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    project.start(JobRequest(id="plan", kind="plan"))
    view = wait(project)

    assert (view.job.state, view.job.say) == ("ready", "The plan is ready. Change what you like, then write the examples.")
    assert [(axis.name, axis.values) for axis in view.plan.axes] == [
        ("difficulty", ("easy", "medium", "hard")), ("area", ("north", "south", "east", "west"))]
    assert view.plan.count == 40
    assert call(studio, "POST", f"/p/{project.id}/api/studio/proposal", Offer(job="plan"))[:2] == (
        409, {"say": "A plan needs no confirmation. It is already on the page."})

    edited = project.set_plan(view.plan.model_copy(update={"count": 20, "guidance": "Keep it short."}))
    assert (edited.plan.count, project.view().plan.guidance) == (20, "Keep it short.")
    project.start(JobRequest(id="plan-again", kind="plan"))
    assert wait(project).plan.count == 20


def test_a_reply_that_names_one_passage_a_thousand_times_is_refused_and_the_example_cites_it_once(opening, tmp_path, home):
    repeat = """if request["purpose"] == "studio.write" and request["attempts"] == 0:
    for one in reply["examples"]:
        one["passages"] = one["passages"] * 1000"""
    studio = opening(fake_edited(tmp_path, repeat))
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    project.add_file(Upload(role="material", name="rules.txt", text="A tarn tile needs open ground. " * 30))
    project.set_plan(PLAN.model_copy(update={"count": 2}))

    view = run_job(project, "generate", id="first")
    project.offer(Offer(job="first"))

    assert view.job.say == "2 of 2 written."
    row = answers(project)[0]
    _, card, _ = call(studio, "GET", f"/p/{project.id}/api/card/{row.card}")
    cited = next(part for part in card["parts"] if part["key"] == row.key)["view"]["thread"]
    assert [remark["body"] for remark in cited] == [("A tarn tile needs open ground. " * 30).strip()]
    pool = next((home / "projects" / project.id / "workbench").glob("pool.*.json"))
    assert pool.stat().st_size < 20_000


def until_the_job_ends(project) -> None:
    end = time.monotonic() + 30
    while project._jobs.running() and time.monotonic() < end:
        time.sleep(0.01)


def let_the_job_end_after_the_next_sync(project) -> None:
    sync, first = project._sync, []

    def sync_then_let_the_job_end(seen=None) -> None:
        sync(seen)
        if not first:
            first.append(True)
            until_the_job_ends(project)

    project._sync = sync_then_let_the_job_end


def test_a_plan_job_that_ends_after_a_view_synced_shows_as_running_with_no_plan_in_that_view(opening):
    studio = opening(fake(sleep=300))
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    project.start(JobRequest(id="plan", kind="plan"))
    let_the_job_end_after_the_next_sync(project)
    view = project.view()

    assert (view.job.state, view.plan, view.project.job) == ("running", None, "running")
    assert [axis.name for axis in project.view().plan.axes] == ["difficulty", "area"]


def test_a_plan_job_that_ends_after_a_view_read_it_shows_as_running_with_no_plan_in_that_view(opening):
    studio = opening(fake(sleep=300))
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    project.start(JobRequest(id="plan", kind="plan"))
    read, first = project._job, []

    def read_then_let_the_job_end():
        job = read()
        if not first:
            first.append(True)
            until_the_job_ends(project)
        return job

    project._job = read_then_let_the_job_end
    view = project.view()

    assert (view.job.state, view.plan, view.project.job) == ("running", None, "running")
    after = project.view()
    assert (after.job.state, [axis.name for axis in after.plan.axes], after.project.job) == (
        "ready", ["difficulty", "area"], "ready")


def test_a_job_that_has_published_its_result_is_over_while_its_thread_still_lives(opening, monkeypatch):
    published, release, work = threading.Event(), threading.Event(), jobs.Jobs._work

    def work_then_stay_alive(self, run, folder) -> None:
        work(self, run, folder)
        published.set()
        release.wait(30)

    monkeypatch.setattr(jobs.Jobs, "_work", work_then_stay_alive)
    studio = opening(fake())
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    project.start(JobRequest(id="plan", kind="plan"))
    assert published.wait(30)
    try:
        view = project.add_file(Upload(role="material", name="rules.txt", text="A tarn never touches a ridge."))
        edited = project.set_plan(PLAN.model_copy(update={"count": 7}))
        stopped = project.cancel("plan")
        published.clear()
        project.start(JobRequest(id="first", kind="generate"))
        assert published.wait(30)
        second = project.view()
    finally:
        release.set()
    until(lambda: not any(thread.name.startswith("job-") for thread in threading.enumerate()))

    assert (view.job.state, view.plan and [axis.name for axis in view.plan.axes], [f.name for f in view.files]) == (
        "ready", ["difficulty", "area"], ["rules.txt"])
    assert (edited.job.state, edited.plan.count, project.view().plan.count) == ("ready", 7, 7)
    assert (stopped.job.id, stopped.job.state) == ("plan", "ready")
    assert (second.job.id, second.job.state, second.job.say) == ("first", "ready", "7 of 7 written.")


def say_when_asked(monkeypatch, method: str, thread: str) -> threading.Event:
    """Set once the named thread has asked the jobs for `method`. The test then knows the thread got that far."""
    asked, ask = threading.Event(), getattr(jobs.Jobs, method)

    def ask_and_say_so(self, *args):
        if threading.current_thread().name == thread:
            asked.set()
        return ask(self, *args)

    monkeypatch.setattr(jobs.Jobs, method, ask_and_say_so)
    return asked


def test_a_stop_that_arrives_while_the_result_is_written_leaves_the_result(opening, monkeypatch):
    writing, release, write = threading.Event(), threading.Event(), jobs.write_atomic

    def write_slowly(path, text) -> None:
        if path.name == "draft.json":
            writing.set()
            release.wait(30)
        write(path, text)

    monkeypatch.setattr(jobs, "write_atomic", write_slowly)
    studio = opening(fake())
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    asked = say_when_asked(monkeypatch, "cancel", "stop")
    project.start(JobRequest(id="plan", kind="plan"))
    assert writing.wait(30)
    stop = threading.Thread(target=project.cancel, args=("plan",), name="stop")
    stop.start()
    assert asked.wait(30)
    stop.join(1.0)
    waited = stop.is_alive()
    release.set()
    stop.join(30)

    view = project.view()
    assert (waited, view.job.state, view.job.say, [axis.name for axis in view.plan.axes]) == (
        True, "ready", "The plan is ready. Change what you like, then write the examples.", ["difficulty", "area"])


def test_no_reader_sees_a_job_as_running_while_its_result_is_on_disk(opening, monkeypatch):
    written, release, write = threading.Event(), threading.Event(), jobs.write_atomic

    def write_then_wait(path, text) -> None:
        write(path, text)
        if path.name == "draft.json":
            written.set()
            release.wait(30)

    monkeypatch.setattr(jobs, "write_atomic", write_then_wait)
    studio = opening(fake())
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    asked = say_when_asked(monkeypatch, "_live", "reader")
    project.start(JobRequest(id="plan", kind="plan"))
    assert written.wait(30)
    seen = []
    reader = threading.Thread(target=lambda: seen.append(project.view()), name="reader")
    reader.start()
    assert asked.wait(30)
    reader.join(1.0)
    waited = reader.is_alive()
    release.set()
    reader.join(30)

    assert (waited, [(view.job.state, [axis.name for axis in view.plan.axes]) for view in seen]) == (
        True, [("ready", ["difficulty", "area"])])


def test_a_draft_that_cannot_be_stored_is_a_failed_job_that_says_why(opening, monkeypatch):
    write = jobs.write_atomic

    def no_room_for_the_draft(path, text) -> None:
        if path.name == "draft.json":
            raise OSError("No space left on device")
        write(path, text)

    monkeypatch.setattr(jobs, "write_atomic", no_room_for_the_draft)
    studio = opening(fake())
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    project.start(JobRequest(id="plan", kind="plan"))

    view = wait(project)

    assert (view.job.state, view.job.say, view.plan) == (
        "failed", "The job stopped on an error (OSError: No space left on device). Run it again.", None)


def test_a_failure_that_cannot_be_stored_at_first_is_a_failed_job_that_says_so(opening, monkeypatch):
    write, refused = jobs.write_atomic, []

    def no_room_the_first_time(path, text) -> None:
        if path.name == "error.json" and not refused:
            refused.append(text)
            raise OSError("No space left on device")
        write(path, text)

    monkeypatch.setattr(jobs, "write_atomic", no_room_the_first_time)
    studio = opening(fake("broken"))
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    project.start(JobRequest(id="plan", kind="plan"))

    view = wait(project)

    assert (len(refused), view.job.state, view.job.say) == (
        1, "failed", "The job stopped on an error (OSError: No space left on device). Run it again.")


def hold_the_result_until_a_stop(monkeypatch) -> threading.Event:
    """A plan job does all its work, then keeps its result back until a stop is asked for."""
    done, plan = threading.Event(), jobs.RUNNERS["plan"]

    def work_then_wait_for_a_stop(run):
        draft = plan(run)
        done.set()
        run.stop.wait(30)
        return draft

    monkeypatch.setitem(jobs.RUNNERS, "plan", work_then_wait_for_a_stop)
    return done


def test_a_job_that_is_stopped_after_its_work_is_done_writes_no_result(opening, monkeypatch):
    done = hold_the_result_until_a_stop(monkeypatch)
    studio = opening(fake())
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    project.start(JobRequest(id="plan", kind="plan"))
    assert done.wait(30)

    stopped = project.cancel("plan")

    assert (stopped.job.state, stopped.job.say, stopped.plan) == ("cancelled", "Stopped. Nothing was changed.", None)
    assert (project.view().job.say, project.view().plan) == ("Stopped. Nothing was changed.", None)


def test_a_job_that_the_app_stops_after_its_work_is_done_is_interrupted_and_has_no_result(opening, monkeypatch):
    done = hold_the_result_until_a_stop(monkeypatch)
    first = opening(fake())
    project = first.project(first.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    project.start(JobRequest(id="plan", kind="plan"))
    assert done.wait(30)

    first.close()

    view = opening(fake()).project(project.id).view()
    assert (view.job.state, view.plan) == ("interrupted", None)
    assert view.job.say == "The app stopped while this was running. Run it again: finished model calls are kept."


def test_the_app_does_not_let_go_of_the_home_while_a_result_is_written(opening, monkeypatch):
    writing, release, write = threading.Event(), threading.Event(), jobs.write_atomic
    runs, plan = [], jobs.RUNNERS["plan"]

    def write_slowly(path, text) -> None:
        if path.name == "draft.json":
            writing.set()
            release.wait(30)
        write(path, text)

    def plan_and_keep_the_run(run):
        runs.append(run)
        return plan(run)

    monkeypatch.setattr(jobs, "write_atomic", write_slowly)
    monkeypatch.setattr(jobs, "STOP_SECONDS", 0.05)
    monkeypatch.setitem(jobs.RUNNERS, "plan", plan_and_keep_the_run)
    asked = say_when_asked(monkeypatch, "close", "closing")
    first = opening(fake())
    project = first.project(first.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    project.start(JobRequest(id="plan", kind="plan"))
    assert writing.wait(30)
    closing = threading.Thread(target=first.close, name="closing")
    closing.start()
    assert asked.wait(30)
    closing.join(1.0)
    held, told_to_stop = closing.is_alive(), runs[0].stop.is_set()
    release.set()
    closing.join(30)

    view = opening(fake()).project(project.id).view()
    assert (held, told_to_stop, view.job.state, [axis.name for axis in view.plan.axes]) == (
        True, False, "ready", ["difficulty", "area"])


def test_a_job_that_fails_after_the_app_stopped_it_is_interrupted_and_reports_no_failure(opening, monkeypatch):
    started = threading.Event()

    def wait_for_a_stop_then_fail(run):
        started.set()
        run.stop.wait(30)
        raise RuntimeError("the model process was killed")

    monkeypatch.setitem(jobs.RUNNERS, "plan", wait_for_a_stop_then_fail)
    first = opening(fake())
    project = first.project(first.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    project.start(JobRequest(id="plan", kind="plan"))
    assert started.wait(30)

    first.close()

    view = opening(fake()).project(project.id).view()
    assert (view.job.state, view.job.say) == (
        "interrupted", "The app stopped while this was running. Run it again: finished model calls are kept.")


REFUSED_WHILE_DRAFTING = (409, {"say": "The model is drafting the plan now. Wait for it, or stop it."})
BUSY = (409, {"say": "The model is still working on the last request. Wait for it, or stop it."})
SET = "question,answer\nWho moves first?,The youngest player.\nHow many tiles?,Three tiles.\n"


def test_a_plan_is_not_saved_while_a_plan_job_runs_or_ends_during_the_save(opening):
    studio = opening(fake(sleep=300))
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    mine = PLAN.model_copy(update={"count": 7})
    project.start(JobRequest(id="plan", kind="plan"))

    assert call(studio, "POST", f"/p/{project.id}/api/studio/plan", mine)[:2] == REFUSED_WHILE_DRAFTING
    let_the_job_end_after_the_next_sync(project)
    assert call(studio, "POST", f"/p/{project.id}/api/studio/plan", mine)[:2] == REFUSED_WHILE_DRAFTING

    drafted = project.view()
    assert (drafted.job.state, [axis.name for axis in drafted.plan.axes], drafted.plan.count) == (
        "ready", ["difficulty", "area"], 40)
    assert (project.set_plan(mine).plan.count, project.view().plan.count) == (7, 7)


def test_a_plan_is_saved_while_examples_are_written(opening):
    studio = opening(fake(sleep=300))
    project = setup_project(studio, 16)
    project.start(JobRequest(id="first", kind="generate"))
    try:
        status, body, _ = call(studio, "POST", f"/p/{project.id}/api/studio/plan", PLAN.model_copy(update={"count": 7}))

        assert (status, body["plan"]["count"], body["job"]["state"]) == (200, 7, "running")
    finally:
        project.cancel("first")


def test_no_result_is_applied_and_no_file_goes_while_a_plan_job_ends_during_the_request(opening):
    studio = opening(fake(sleep=300))
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    file = project.add_file(Upload(role="set", name="a.csv", text=SET)).files[0].id
    project.start(JobRequest(id="imp", kind="import"))
    assert wait(project).job.state == "ready"

    project.start(JobRequest(id="plan", kind="plan"))
    let_the_job_end_after_the_next_sync(project)
    assert call(studio, "POST", f"/p/{project.id}/api/studio/proposal", Offer(job="imp"))[:2] == BUSY

    # New material gives the second plan job a question the reply cache has no answer to, so it is still at work.
    project.add_file(Upload(role="material", name="rules.txt", text="A tarn never touches a ridge."))
    project.start(JobRequest(id="again", kind="plan"))
    let_the_job_end_after_the_next_sync(project)
    assert call(studio, "POST", f"/p/{project.id}/api/studio/files/{file}/remove")[:2] == (
        409, {"say": "The model is reading the files now. Stop the job or wait until it ends."})
    assert (project.view().project.stage, [f.name for f in project.view().files]) == ("setup", ["rules.txt", "a.csv"])


def test_no_job_starts_while_a_plan_job_ends_during_the_request(opening):
    studio = opening(fake(sleep=300))
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    project.start(JobRequest(id="plan", kind="plan"))
    let_the_job_end_after_the_next_sync(project)

    assert call(studio, "POST", f"/p/{project.id}/api/studio/jobs", JobRequest(id="first", kind="generate"))[:2] == BUSY
    status, body, _ = call(studio, "POST", f"/p/{project.id}/api/studio/jobs", JobRequest(id="first", kind="generate"))
    assert (status, body["job"]["id"], [axis["name"] for axis in body["plan"]["axes"]]) == (202, "first", ["difficulty", "area"])
    project.cancel("first")


NEWER = (409, {"say": "A newer request was made after this one. Reload the page to see it."})


def model_that_is_down_while_a_file_exists(tmp_path):
    """A model command, and the file that takes the model down while it exists."""
    down = tmp_path / "down"
    model = tmp_path / "model.py"
    model.write_text(f"""import pathlib, subprocess, sys
raw = sys.stdin.read()
if pathlib.Path({str(down)!r}).exists():
    sys.stderr.write("the model is down\\n")
    sys.exit(1)
sys.stdout.write(subprocess.run({fake().split()!r}, input=raw, capture_output=True, text=True, check=True).stdout)
""")
    return f"{sys.executable} {model}", down


def test_a_job_that_a_newer_one_replaced_does_not_run_again(opening, tmp_path):
    cmd, down = model_that_is_down_while_a_file_exists(tmp_path)
    studio = opening(cmd)
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    down.write_text("")
    project.start(JobRequest(id="first", kind="plan"))
    assert wait(project).job.state == "failed"
    down.unlink()
    project.start(JobRequest(id="second", kind="plan"))
    assert wait(project).job.state == "ready"

    again = call(studio, "POST", f"/p/{project.id}/api/studio/jobs", JobRequest(id="first", kind="plan"))[:2]

    view = project.view()
    assert again == NEWER
    assert (view.job.id, view.job.state, [axis.name for axis in view.plan.axes]) == ("second", "ready", ["difficulty", "area"])
    project.set_plan(PLAN.model_copy(update={"count": 7}))
    project.start(JobRequest(id="set", kind="generate"))
    written = wait(project)
    assert (written.job.id, written.job.state, written.job.say) == ("set", "ready", "7 of 7 written.")
    assert call(studio, "POST", f"/p/{project.id}/api/studio/jobs", JobRequest(id="second", kind="plan"))[:2] == NEWER
