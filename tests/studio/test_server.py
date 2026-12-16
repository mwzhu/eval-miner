"""The studio's HTTP contract, and the engine behind it: reached through its own handler and never written by the studio."""

from __future__ import annotations

import ast
import http.client
import inspect
import json
import shutil
import threading
from pathlib import Path
from unittest import mock

import pytest

import evalminer
from evalminer.studio import server, store
from evalminer.studio.model import Home, JobRequest, NewProject, Offer, StudioView
from evalminer.workbench import server as engine
from evalminer.workbench import session
from evalminer.workbench.session import Workbench, open_workbench
from tests.studio.conftest import PLAN, answers, call, fake, judge, new_set, note, run_job, wait
from tests.studio.test_stream import Crash

STATIC = Path(engine.__file__).with_name("static")
SOURCE = Path(evalminer.__file__).parent


def test_pages_and_redirects_follow_the_stage_of_the_project(opening):
    studio = opening()
    _, card, _ = call(studio, "POST", "/api/projects", NewProject(sentence="Rulings for the invented board game Tarn."))
    id = card["id"]

    assert id == "rulings-for-the-invented-board-game"
    status, body, headers = call(studio, "GET", "/")
    assert (status, body, headers["Content-Type"]) == (200, (STATIC / "studio.html").read_bytes(), "text/html")
    status, body, _ = call(studio, "GET", "/static/app.js")
    assert (status, body) == (200, (STATIC / "app.js").read_bytes())
    assert call(studio, "GET", "/static/../server.py")[0] == 404
    status, _, headers = call(studio, "GET", f"/p/{id}")
    assert (status, headers["Location"]) == (302, f"/p/{id}/")
    status, _, headers = call(studio, "GET", f"/p/{id}/")
    assert (status, headers["Location"]) == (302, f"/#p={id}")
    assert call(studio, "GET", f"/p/{id}/api/state")[:2] == (404, {"say": "This eval set has no examples yet."})
    assert call(studio, "POST", f"/p/{id}/api/commit", {"id": "c", "base": 0})[:2] == (
        404, {"say": "This eval set has no examples yet."})

    project = studio.project(id)
    project.set_plan(PLAN)
    status, body, _ = call(studio, "POST", f"/p/{id}/api/studio/jobs", JobRequest(id="first", kind="generate"))
    assert (status, StudioView.model_validate(body).job.id) == (202, "first")
    wait(project)
    status, body, _ = call(studio, "POST", f"/p/{id}/api/studio/proposal", Offer(job="first"))
    assert (status, StudioView.model_validate(body).project.stage) == (200, "open")
    status, body, _ = call(studio, "GET", f"/p/{id}/")
    assert (status, body) == (200, (STATIC / "index.html").read_bytes())
    status, body, _ = call(studio, "GET", f"/p/{id}/static/app.js")
    assert (status, body) == (200, (STATIC / "app.js").read_bytes())


def test_wrong_requests_answer_with_a_sentence(opening):
    studio = opening()
    _, card, _ = call(studio, "POST", "/api/projects", NewProject(sentence="Rulings for the invented board game Tarn."))
    base = f"/p/{card['id']}/api/studio"

    assert call(studio, "GET", "/p/nope/api/studio")[:2] == (404, {"say": "There is no eval set with this address."})
    assert call(studio, "GET", "/p/..%2F..%2Fetc/api/studio")[:2] == (
        404, {"say": "There is no eval set with this address."})
    assert call(studio, "GET", "/api/nope")[:2] == (404, {"say": "Route not found."})
    assert call(studio, "GET", f"{base}/nope")[:2] == (404, {"say": "Route not found."})
    assert call(studio, "POST", f"/p/{card['id']}")[:2] == (404, {"say": "Route not found."})
    assert call(studio, "POST", "/api/projects", {"sentence": 7})[:2] == (
        422, {"say": "Invalid sentence. Input should be a valid string"})
    assert call(studio, "POST", "/api/projects", {"sentence": "x" * 4001})[:2] == (
        422, {"say": "Keep the sentence under 4000 characters. Put longer text in a material file."})
    assert call(studio, "POST", f"{base}/jobs", {"id": "a", "kind": "sing"})[:2] == (
        422, {"say": "Invalid kind. Input should be 'plan', 'generate', 'revise' or 'import'"})
    assert call(studio, "POST", f"{base}/jobs", {"id": "a/b", "kind": "generate"})[:2] == (
        422, {"say": "Choose a job id of letters, digits, - and _."})
    assert call(studio, "POST", f"{base}/jobs", {"id": "a", "kind": "generate"})[:2] == (
        409, {"say": "Draft a plan or write one before the examples are written."})
    assert call(studio, "POST", f"{base}/jobs", {"id": "a", "kind": "revise"})[:2] == (
        409, {"say": "There is no set to revise yet. Write the first examples."})
    assert call(studio, "POST", f"{base}/proposal", Offer(job="nope"))[:2] == (404, {"say": "Job not found."})
    assert call(studio, "POST", f"{base}/plan", PLAN.model_copy(update={"task": " "}))[:2] == (
        422, {"say": "Say what the evaluated system is asked to do."})
    tagged = {**PLAN.model_dump(mode="json"), "axes": [{"name": "kind", "values": ["a", "b"]}]}
    assert call(studio, "POST", f"{base}/plan", tagged)[:2] == (
        422, {"say": "Choose another name than “kind”. The workbench uses it."})


def test_home_lists_the_eval_sets_newest_first_with_their_stage(opening):
    studio = opening()
    first = new_set(studio, sentence="Rulings for the invented board game Tarn.")
    call(studio, "POST", "/api/projects", NewProject(sentence="A second topic.", name="  Second   set "))
    call(studio, "POST", "/api/projects", NewProject())
    call(studio, "POST", "/api/projects", NewProject())

    status, body, _ = call(studio, "GET", "/api/home")

    home = Home.model_validate(body)
    assert (status, home.model.connected, home.model.label) == (200, True, "python fake_model.py")
    assert [(card.id, card.name, card.stage, card.examples, card.job) for card in home.projects] == [
        ("untitled-eval-set-2", "Untitled eval set", "setup", 0, None),
        ("untitled-eval-set", "Untitled eval set", "setup", 0, None),
        ("second-set", "Second set", "setup", 0, None),
        (first.id, "Rulings for the invented board game", "open", 11, "used"),
    ]


def test_every_engine_route_under_a_project_is_the_engines_own_answer(opening):
    studio = opening()
    project = new_set(studio)
    row = answers(project, decision="in")[0]
    judge(project, row.key, "out", "not a real rule")
    base = f"/p/{project.id}"
    stale = json.dumps({"id": "late", "base": 0, "judgements": [{"item": row.key, "decision": "in"}]}).encode()
    preview = json.dumps({"id": "look", "base": 1, "judgements": [{"item": row.key, "decision": "in", "revises": 1}]}).encode()
    requests = [
        ("GET", "/api/state", {}, b""), ("GET", "/api/batch", {"k": ["3"]}, b""), ("GET", f"/api/card/{row.card}", {}, b""),
        ("GET", "/api/items", {"kind": ["claim"], "decision": ["out"]}, b""), ("GET", "/api/policy", {}, b""),
        ("GET", "/api/versions", {}, b""), ("GET", "/api/diff", {"from": ["0"], "to": ["1"]}, b""),
        ("GET", "/api/card/case:nope", {}, b""), ("GET", "/api/nope", {}, b""),
        ("POST", "/api/preview", {}, preview), ("POST", "/api/commit", {}, stale), ("POST", "/api/commit", {}, b"{"),
    ]

    for method, path, query, body in requests:
        through = server.handle(studio, method, base + path, query, body)
        assert through == engine.handle(project.workbench, method, path, query, body), path
    assert [server.handle(studio, method, base + path, query, body)[0] for method, path, query, body in requests] == [
        200, 200, 200, 200, 200, 200, 200, 404, 404, 200, 409, 422]


def test_the_studio_never_commits_and_the_engine_log_holds_only_what_the_page_sent(opening, home, monkeypatch):
    commit, page = Workbench.commit, threading.local()

    def guarded(self, change):
        assert getattr(page, "sending", False), "the studio called commit"
        return commit(self, change)

    def send(studio, path, body):
        page.sending = True
        try:
            return call(studio, "POST", path, body)
        finally:
            page.sending = False

    monkeypatch.setattr(Workbench, "commit", guarded)
    studio = opening()
    project = new_set(studio)
    base = f"/p/{project.id}/api"
    log = home / "projects" / project.id / "workbench" / "log.jsonl"
    rows = answers(project, decision="in")
    send(studio, f"{base}/commit", {"id": "c1", "base": 0, "judgements": [
        {"item": rows[2].key, "decision": "out", "text": "lesson: difficulty=easy"}]})
    send(studio, f"{base}/commit", {"id": "c2", "base": 1, "requests": [
        {"id": "n1", "kind": "note", "text": "more: area=north 2"}]})
    before = log.read_bytes()

    run_job(project, "revise", id="notes")
    status, body, _ = call(studio, "POST", f"{base}/studio/proposal", Offer(job="notes"))
    proposal = StudioView.model_validate(body).proposal
    call(studio, "POST", f"{base}/studio/proposal", Offer(job="notes", parts=()))
    run_job(project, "revise", id="notes-again")
    status, body, _ = call(studio, "POST", f"{base}/studio/proposal", Offer(job="notes-again"))
    again = StudioView.model_validate(body).proposal
    call(studio, "POST", f"{base}/studio/plan", project.view().plan)

    assert (status, len(before.splitlines()), log.read_bytes() == before) == (200, 2, True)
    assert (again.change.base, again.change.add_rules) == (2, proposal.change.add_rules)
    assert [rule.when[0].model_dump() for rule in again.change.add_rules] == [{"facet": "difficulty", "values": ("easy",)}]
    status, receipt, _ = send(studio, f"{base}/commit", again.change)
    assert (status, receipt["seq"], len(log.read_bytes().splitlines())) == (200, 3, 3)
    assert json.loads(log.read_bytes().splitlines()[-1])["change"] == again.change.model_dump(mode="json")


def test_only_the_proposals_own_change_moves_the_set_to_the_proposed_version(opening):
    """`stubborn` breaks the waiting lesson with both new examples, so the proposal locks that lesson into its change."""
    studio = opening(fake("stubborn"))
    project = new_set(studio)
    note(project, "check: seasons | Does the question name a season? | yes")
    run_job(project, "revise", id="notes")
    waiting = project.offer(Offer(job="notes")).proposal
    project.workbench.commit(waiting.change)
    run_job(project, "generate", id="more", count=2)
    proposal = project.offer(Offer(job="more")).proposal
    base = f"/p/{project.id}/api"
    _, state, _ = call(studio, "GET", f"{base}/state")
    bare = {"id": "bare", "base": proposal.change.base, "rebase": state["rebase"]["rebase"]}
    no_lesson = {**proposal.change.model_dump(mode="json"), "add_rules": []}
    refused = (409, {"say": "The proposed version comes with its own change. Apply the proposal as it is, or discard it."})

    assert (proposal.parts[0].locked, len(proposal.change.add_rules), proposal.diff.cases_in) == (True, 1, (12, 12))
    assert bare["rebase"] == proposal.change.rebase
    assert call(studio, "POST", f"{base}/commit", bare)[:2] == refused
    assert call(studio, "POST", f"{base}/commit", no_lesson)[:2] == refused
    assert (project.workbench.seq, project.view().project.examples) == (2, 12)

    status, receipt, _ = call(studio, "POST", f"{base}/commit", proposal.change)
    retry = call(studio, "POST", f"{base}/commit", proposal.change)
    late = {"id": "late", "base": 3, "rebase": proposal.change.rebase}
    assert (status, receipt["seq"], receipt["diff"]["cases_in"], retry[:2]) == (200, 3, [12, 12], (200, receipt))
    assert call(studio, "POST", f"{base}/commit", late)[:2] == (409, {"say": "There is no proposed version to apply."})
    assert project.view().project.examples == 12


def test_only_a_landings_own_change_moves_the_set_to_the_revision_the_landing_made(opening, home, monkeypatch):
    """Invariant G of STREAM.md. A landing that died between its install and its commit leaves the one change that may rebase."""
    studio = opening()
    project = new_set(studio)
    judge(project, answers(project)[4].key, "in")
    base = f"/p/{project.id}/api"
    row = call(studio, "GET", f"{base}/studio/stream")[1]["rows"][1]
    typed = {"by": "e1", "id": row["id"], "title": row["example"]["title"], "input": row["example"]["input"],
             "answer": "A typed ruling.", "points": row["example"]["points"]}

    def dies(project, change):
        raise Crash

    with monkeypatch.context() as patch:
        patch.setattr(server, "_commit", dies)
        with pytest.raises(Crash):
            call(studio, "POST", f"{base}/studio/edit", typed)
    own = store.read_head(home / "projects" / project.id, 1).pending.change
    _, state, _ = call(studio, "GET", f"{base}/state")
    view = StudioView.model_validate(call(studio, "GET", f"{base}/studio")[1])
    bare = {"id": "bare", "base": 1, "rebase": own.rebase}
    no_keep = {**own.model_dump(mode="json"), "judgements": []}
    refused = (409, {"say": "The proposed version comes with its own change. Apply the proposal as it is, or discard it."})

    assert (state["rebase"]["rebase"], len(own.judgements), view.proposal, view.to_land) == (own.rebase, 2, None, 1)
    assert call(studio, "POST", f"{base}/commit", bare)[:2] == refused
    assert call(studio, "POST", f"{base}/commit", no_keep)[:2] == refused
    assert (project.workbench.seq, project.view().project.version) == (1, 0)

    status, landing, _ = call(studio, "POST", f"{base}/studio/land", {})
    retry = call(studio, "POST", f"{base}/commit", own)
    late = {"id": "late", "base": 2, "rebase": own.rebase}
    assert (status, landing["receipt"]["seq"], retry[:2]) == (200, 2, (200, landing["receipt"]))
    assert project.workbench.history()[-1].change == own
    assert call(studio, "POST", f"{base}/commit", late)[:2] == (409, {"say": "There is no proposed version to apply."})
    assert [(one["example"]["answer"], one["state"]) for one in landing["stream"]["rows"] if one["family"] == row["family"]] == [
        ("A typed ruling.", "kept")]
    assert (project.workbench.seq, project.view().project.version, project.view().to_land) == (2, 1, 0)


def test_a_studio_project_folder_is_a_run_folder_that_evalminer_serve_opens_as_it_is(opening, home):
    studio = opening()
    project = new_set(studio)
    judge(project, answers(project, decision="in")[0].key, "out", "not a real rule")
    through = [call(studio, "GET", f"/p/{project.id}{path}")[:2] for path in ("/api/state", "/api/policy", "/api/versions")]
    studio.close()

    assert inspect.signature(engine.make_server).parameters["handle"].default is engine.handle
    with mock.patch.object(session, "build_pool", side_effect=AssertionError("the miner's importer ran")):
        bench = open_workbench(home / "projects" / project.id, "dana")
    try:
        direct = []
        for path in ("/api/state", "/api/policy", "/api/versions"):
            status, headers, data = engine.handle(bench, "GET", path, {}, b"")
            direct.append((status, json.loads(data)))
        assert direct == through
        assert (bench.version, bench.state().health.cases_in) == (1, 10)
    finally:
        bench.close()


def test_a_revision_copy_that_a_crash_cut_short_is_finished_when_the_studio_opens_again(opening, home):
    first = opening()
    project = new_set(first)
    judge(project, answers(project, decision="in")[1].key, "out", "fix: a tarn is a lake tile")
    run_job(project, "revise", id="notes")
    proposal = project.offer(Offer(job="notes")).proposal
    folder = home / "projects" / project.id
    first.close()
    old, new = folder / "studio" / "rev" / "0000", folder / "studio" / "rev" / "0001"
    stamp = proposal.change.rebase
    shutil.copy(old / "ledger.jsonl", folder / "ledger.jsonl")
    (folder / "workbench" / f"pool.{stamp}.json").unlink()
    (folder / "studio" / "rev" / "writing-leftover").mkdir()

    studio = opening()
    view = studio.project(project.id).view()

    assert (view.proposal.change, view.proposal.diff) == (proposal.change, proposal.diff)
    assert (folder / "ledger.jsonl").read_bytes() == (new / "ledger.jsonl").read_bytes()
    assert (folder / "workbench" / f"pool.{stamp}.json").exists()
    assert sorted(path.name for path in (folder / "studio" / "rev").iterdir()) == ["0000", "0001"]
    status, receipt, _ = call(studio, "POST", f"/p/{project.id}/api/commit", proposal.change)
    assert (status, receipt["version"]) == (200, 2)


def test_an_install_that_fails_is_finished_on_the_next_request_and_the_first_version_survives(opening, home, monkeypatch):
    studio = opening()
    project = new_set(studio)
    judged = answers(project, decision="in")[1]
    judge(project, judged.key, "out", "fix: a tarn is a lake tile")
    run_job(project, "revise", id="notes")
    folder = home / "projects" / project.id
    first = json.loads((folder / "workbench" / "log.jsonl").read_text().splitlines()[0])["fingerprint"]
    put, disk_full = store.put, [True]

    def flaky(path: Path, data: bytes) -> None:
        if disk_full[0] and path == folder / "ledger.jsonl":
            raise OSError("no space left on device")
        put(path, data)

    monkeypatch.setattr(store, "put", flaky)
    offer, base = Offer(job="notes"), f"/p/{project.id}/api"
    failed = {"say": "A file could not be read or written. Try again."}

    assert call(studio, "POST", f"{base}/studio/proposal", offer)[:2] == (500, failed)
    assert call(studio, "POST", f"{base}/studio/proposal", offer)[:2] == (500, failed)
    assert (folder / "workbench" / f"pool.{first}.json").exists()
    assert sorted(path.name for path in (folder / "studio" / "rev").iterdir()) == ["0000", "0001"]
    assert call(studio, "GET", f"{base}/state")[:2] == (500, failed)

    disk_full[0] = False
    status, body, _ = call(studio, "POST", f"{base}/studio/proposal", offer)
    proposal = StudioView.model_validate(body).proposal
    assert (status, proposal.change.base, proposal.diff.cases_in) == (200, 1, (10, 11))
    status, receipt, _ = call(studio, "POST", f"{base}/commit", proposal.change)
    assert (status, receipt["version"]) == (200, 2)
    studio.close()

    again = opening().project(project.id)
    view = again.view()
    assert (view.project.stage, view.project.version, view.project.examples) == ("open", 2, 11)
    assert next(row for row in answers(again) if row.key == judged.key).outcome.by == "judgement"


def test_the_layers_import_only_what_the_design_allows():
    def imports(path: Path) -> set[str]:
        tree = ast.parse(path.read_text())
        found = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
        return found | {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}

    workbench = {name for path in (SOURCE / "workbench").glob("*.py") for name in imports(path)}
    assert [name for name in sorted(workbench) if name.startswith("evalminer.studio")] == []
    assert sorted(name for name in imports(SOURCE / "studio" / "server.py") if name.startswith("evalminer")) == [
        "evalminer.studio.model", "evalminer.studio.project", "evalminer.workbench", "evalminer.workbench.server"]
    pure = {name for file in ("sheet.py", "asks.py") for name in imports(SOURCE / "studio" / file)}
    assert pure & {"os", "subprocess", "pathlib", "threading", "evalminer.workbench.session", "evalminer.store"} == set()
    calls = [f"{path.name}:{node.lineno}" for path in sorted((SOURCE / "studio").glob("*.py"))
             for node in ast.walk(ast.parse(path.read_text()))
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "commit"]
    assert calls == []


@pytest.fixture
def served(opening):
    studio = opening()
    httpd = engine.make_server(studio, 0, handle=server.handle)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield studio, httpd.server_port
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)


def ask(port: int, method: str, path: str, body: bytes | None = None, headers: dict | None = None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        reply = connection.getresponse()
        data = reply.read()
        return reply.status, dict(reply.getheaders()), data
    finally:
        connection.close()


def said(reply: tuple) -> tuple[int, str]:
    return reply[0], json.loads(reply[2])["say"]


def test_over_a_real_socket_the_studio_keeps_the_engines_header_checks(served):
    studio, port = served
    typed = {"Content-Type": "application/json"}

    status, _, data = ask(port, "GET", "/api/home")
    assert (status, Home.model_validate_json(data).projects) == (200, ())
    assert port != 8765
    assert said(ask(port, "GET", "/api/home", headers={"Host": "evil.example"})) == (403, "Use the local workbench address.")
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    assert said(ask(port, "POST", "/api/projects", b"sentence=x", form)) == (415, "Send application/json.")
    assert said(ask(port, "PUT", "/api/projects", b"{}", typed)) == (405, "Use GET or POST.")
    status, _, data = ask(port, "POST", "/api/projects", b'{"sentence": "Rulings for the invented board game Tarn."}', typed)
    assert (status, json.loads(data)["id"]) == (200, "rulings-for-the-invented-board-game")
    status, headers, data = ask(port, "GET", "/p/rulings-for-the-invented-board-game")
    assert (status, headers["Location"], data) == (302, "/p/rulings-for-the-invented-board-game/", b"")
    status, _, data = ask(port, "POST", "/p/rulings-for-the-invented-board-game/api/studio/plan", PLAN.model_dump_json().encode(),
                          typed)
    assert (status, StudioView.model_validate_json(data).plan) == (200, PLAN)
