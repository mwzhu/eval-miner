"""The model runner under a job: the shared reply cache and the bounded call."""

from __future__ import annotations

import os
import signal
import sys
import threading
import time
import tracemalloc

import pytest

from evalminer.llm import Ask, Failed, Oracle
from evalminer.store import Store
from evalminer.studio.asks import PlanReply
from tests.studio.conftest import PLAN, fake


def test_two_projects_that_cache_the_same_reply_at_once_both_succeed(tmp_path, monkeypatch):
    """The first writer is held at its rename until the second writer has finished its own write."""
    replace = os.replace
    held, second_done = threading.Event(), threading.Event()

    def rename(source, target):
        if not held.is_set():
            held.set()
            assert second_done.wait(30), "the second write never finished"
        replace(source, target)

    monkeypatch.setattr("evalminer.store.os.replace", rename)
    cache = Store(tmp_path / "cache")
    ask = Ask("studio.plan", "a prompt", PlanReply)
    outcomes: dict[str, object] = {}

    def project(name: str) -> None:
        try:
            outcomes[name] = Oracle(tmp_path / name, backend="exec", cmd=fake(), store=cache).ask([ask])[0]
        except Exception as error:  # noqa: BLE001
            outcomes[name] = error

    first = threading.Thread(target=project, args=("first",))
    first.start()
    assert held.wait(30), "the first write never reached its rename"
    project("second")
    second_done.set()
    first.join(30)

    assert {name: type(o).__name__ for name, o in outcomes.items()} == {"first": "PlanReply", "second": "PlanReply"}
    assert cache.get("llm", ask.key)["task"] == PLAN.task
    assert sorted(p.name for p in (tmp_path / "cache" / "llm").iterdir()) == [f"{ask.key}.json"]


def test_a_cache_write_that_fails_leaves_no_scratch_file(tmp_path, monkeypatch):
    def refuse(source, target):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("evalminer.store.os.replace", refuse)
    cache = Store(tmp_path / "cache")

    with pytest.raises(OSError, match="No space left on device"):
        cache.put("llm", "k", {"a": 1})

    assert list((tmp_path / "cache" / "llm").iterdir()) == []


def script(tmp_path, name: str, body: str) -> str:
    path = tmp_path / name
    path.write_text(body)
    return f"{sys.executable} {path}"


def bounded(tmp_path, cmd: str, timeout: float = 30, max_output: int = 1_000_000) -> Oracle:
    return Oracle(tmp_path / "run", backend="exec", cmd=cmd, store=Store(tmp_path / "cache"), timeout=timeout,
                  max_output=max_output)


def test_a_command_that_floods_stderr_is_stopped_before_its_time_limit(tmp_path):
    flood = script(tmp_path, "flood.py", "import sys, time\nsys.stderr.write('x' * 2_000_000)\nsys.stderr.flush()\n"
                                         "time.sleep(1000)\n")
    began = time.monotonic()

    outcome = bounded(tmp_path, flood, timeout=5).ask([Ask("studio.plan", "a prompt", PlanReply)])[0]

    assert isinstance(outcome, Failed)
    assert outcome.reason == "the command wrote over 1000000 bytes to stderr"
    assert time.monotonic() - began < 5


def test_only_the_tail_of_a_failed_commands_stderr_is_read(tmp_path):
    noisy = script(tmp_path, "noisy.py", "import sys\nsys.stderr.write('x' * 900_000 + '\\nthe end\\n')\nsys.exit(1)\n")
    # A small reply limit, so the buffer for the reply does not hide what reading stderr holds.
    oracle = bounded(tmp_path, noisy, max_output=10_000)
    tracemalloc.start()
    try:
        outcome = oracle.ask([Ask("studio.plan", "a prompt", PlanReply)])[0]
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert isinstance(outcome, Failed)
    assert outcome.reason == "command exited 1: " + "x" * 292 + "\nthe end"
    assert peak < 200_000, f"{peak} bytes held at once"


def test_a_child_left_behind_by_a_command_that_exits_is_killed(tmp_path):
    pid_file = tmp_path / "child.pid"
    parent = script(tmp_path, "parent.py", f"""import subprocess, sys
reply = subprocess.run({fake().split()!r}, input=sys.stdin.read(), capture_output=True, text=True).stdout
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1000)"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
open({str(pid_file)!r}, "w").write(str(child.pid))
print(reply)
""")
    outcome = bounded(tmp_path, parent).ask([Ask("studio.plan", "a prompt", PlanReply)])[0]
    child = int(pid_file.read_text())
    try:
        assert isinstance(outcome, PlanReply)
        end = time.monotonic() + 5
        while alive(child) and time.monotonic() < end:
            time.sleep(0.02)
        assert not alive(child), "the child outlived the call"
    finally:
        if alive(child):
            os.kill(child, signal.SIGKILL)


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True
