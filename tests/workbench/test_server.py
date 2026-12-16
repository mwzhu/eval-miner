import json
from urllib.parse import quote

import pytest
from pydantic import TypeAdapter

from evalminer import cli
from evalminer.workbench import model, server
from evalminer.workbench.session import open_workbench


@pytest.fixture
def wb(findings_run, run_cache):
    bench = open_workbench(findings_run, "Dana", run_cache)
    yield bench
    bench.close()


def request(wb, path, expected, query=None, change=None, status=200):
    method = "GET" if change is None else "POST"
    body = b"" if change is None else change.model_dump_json().encode()
    code, headers, data = server.handle(wb, method, path, query or {}, body)
    assert code == status, data[:250]
    assert headers["Content-Type"].startswith("application/json")
    assert headers["Cache-Control"] == "no-store"
    assert int(headers["Content-Length"]) == len(data)
    obj = TypeAdapter(expected).validate_json(data)
    assert TypeAdapter(expected).dump_python(obj, mode="json") == json.loads(data)
    return obj


def test_read_and_write_routes(wb):
    assert request(wb, "/api/state", model.StateView).model is None
    assert len(request(wb, "/api/batch", model.Batch, {"k": ["3"]}).cards) == 3
    key = "claim:synth--1004/f-b30ed328ce65"
    card = request(wb, "/api/card/" + quote(key, safe=""), model.Card)
    assert card.parts[1].key == key
    change = model.Change(id="1", base=0, judgements=[model.Judgement(item=key, decision="out")])
    diff = request(wb, "/api/preview", model.Diff, change=change)
    assert wb.seq == 0
    receipt = request(wb, "/api/commit", model.Receipt, change=change)
    assert receipt.diff == diff
    assert request(wb, "/api/policy", model.Policy).one_offs[0].rows[0].key == key
    assert len(request(wb, "/api/versions", list[model.VersionInfo])) == 2
    assert request(wb, "/api/diff", model.Diff, {"from": ["0"], "to": ["1"]}) == diff
    page = request(wb, "/api/items", model.Page, {
        "kind": ["claim"], "decision": ["out"], "by": ["judgement"], "q": ["DEPLOY"], "waiting": ["false"],
        "f.raiser": ["quinn", "pat"], "f.raised by": ["person"], "offset": ["0"], "limit": ["1"], "version": ["1"]
    })
    assert page.total == 1 and page.rows[0].key == key
    stale = change.model_copy(update={"id": "stale"})
    refusal = request(wb, "/api/commit", model.Refusal, change=stale, status=409)
    assert refusal.reason == "stale"
    assert request(wb, "/api/preview", model.Diff, change=stale).refused == refusal


def test_error_envelopes(wb):
    for method, path, query, body, code in (
        ("GET", "/missing", {}, b"", 404), ("POST", "/unknown", {}, b"", 404),
        ("GET", "/api/card/nothing", {}, b"", 404), ("GET", "/api/items", {"limit": ["-1"]}, b"", 422),
        ("GET", "/api/batch", {"k": ["none"]}, b"", 422), ("GET", "/api/diff", {}, b"", 422),
        ("POST", "/api/preview", {}, b"{}", 422), ("POST", "/api/commit", {}, b"{broken", 422),
    ):
        status, headers, data = server.handle(wb, method, path, query, body)
        assert status == code and json.loads(data)["say"]
        assert headers["Cache-Control"] == "no-store"


def test_static_by_bare_name_read_each_time(wb, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "_STATIC", tmp_path)
    (tmp_path / "index.html").write_text("<title>Review</title>")
    assert server.handle(wb, "GET", "/", {}, b"")[2] == b"<title>Review</title>"
    for data in (b"first", b"second"):
        (tmp_path / "app.js").write_bytes(data)
        status, headers, result = server.handle(wb, "GET", "/static/app.js", {}, b"")
        assert result == data and status == 200
        assert headers["Cache-Control"] == "no-store"
    for bad in ("../index.html", "%2e%2e%2Findex.html", "dir/app.js", "%00"):
        assert server.handle(wb, "GET", "/static/" + bad, {}, b"")[0] == 404


def test_cli_defaults_and_lock_failure(wb, findings_run, run_cache, monkeypatch, capsys):
    monkeypatch.setenv("USER", "Pat")
    args = ["serve", "--run-dir", str(findings_run), "--cache", str(run_cache)]
    options = cli._parser().parse_args(args)
    assert (options.reviewer, options.port, options.cache) == ("Pat", 8765, run_cache)
    assert cli.main(args) == 2
    assert "already holds the lock" in capsys.readouterr().err


def test_handoff_route(wb):
    handoff = request(wb, "/api/handoff", model.Handoff)
    assert handoff.command.startswith("evalminer run ") and not handoff.rulings


def test_local_host_and_json_enforced_without_socket():
    from email.message import Message

    headers = Message()
    assert server._check_headers("GET", 8765, headers)[0] == 403
    headers["Host"] = "127.0.0.1:8765"
    assert server._check_headers("GET", 8765, headers) is None
    assert server._check_headers("GET", 8766, headers)[0] == 403
    headers["Content-Type"] = "text/plain"
    assert server._check_headers("POST", 8765, headers)[0] == 415
    headers.replace_header("Content-Type", "application/json; charset=UTF-8")
    assert server._check_headers("POST", 8765, headers)[0] == 400
    headers["Content-Length"] = "2"
    assert server._check_headers("POST", 8765, headers) is None
    headers.replace_header("Host", "localhost:8765")
    assert server._check_headers("POST", 8765, headers) is None
    headers.replace_header("Host", "localhost.invalid:8765")
    assert server._check_headers("POST", 8765, headers)[0] == 403
