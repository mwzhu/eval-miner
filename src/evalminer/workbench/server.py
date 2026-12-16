"""HTTP on 127.0.0.1. JSON to model types and back, no logic."""

from __future__ import annotations

import json
import mimetypes
import threading
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Mapping, Sequence
from urllib.parse import parse_qs, unquote, urlsplit

from pydantic import BaseModel, TypeAdapter, ValidationError

from evalminer.workbench.model import Change, Decision, ItemKind, Refused, Term
from evalminer.workbench.session import NotSaved, Workbench

_STATIC = Path(__file__).with_name("static")
Response = tuple[int, dict[str, str], bytes]


def _response(status: int, data: bytes, content_type: str) -> Response:
    return status, {"Content-Type": content_type, "Cache-Control": "no-store", "Content-Length": str(len(data))}, data


def _json(data: BaseModel | list | dict, status: int = 200) -> Response:
    if isinstance(data, BaseModel):
        data = data.model_dump(mode="json")
    elif isinstance(data, list):
        data = [item.model_dump(mode="json") for item in data]
    return _response(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")


def _static(path: str) -> Response:
    name = "index.html" if path == "/" else unquote(path.removeprefix("/static/"))
    if name and not name.startswith(".") and not any(c in name for c in ("/", "\\", "\0")):
        file = _STATIC / name
        if not file.is_symlink() and file.is_file():
            return _response(200, file.read_bytes(), mimetypes.guess_type(name)[0] or "application/octet-stream")
    return _json({"say": "Static file not found."}, 404)


def _read(workbench: Workbench, path: str, query: Mapping[str, Sequence[str]]) -> Response:
    def param(name: str, default=None):
        values = query.get(name)
        return values[-1] if values else default

    def number(name: str, default=None) -> int:
        raw = param(name, default)
        if raw is None or not str(raw).isdecimal():
            raise ValueError(f"Supply a non-negative integer for {name}.")
        return int(raw)

    if path == "/" or path.startswith("/static/"):
        return _static(path)
    if path == "/api/state":
        return _json(workbench.state())
    if path == "/api/batch":
        return _json(workbench.batch(number("k", 5), tuple(query.get("skip", ()))))
    if path.startswith("/api/card/"):
        return _json(workbench.card(unquote(path.removeprefix("/api/card/"))))
    if path == "/api/items":
        by = param("by")
        if by not in (None, "judgement", "rule", "mined", "empty"):
            raise ValueError("Choose judgement, rule, mined or empty for by.")
        where = [Term(facet=k[2:], values=tuple(values)) for k, values in query.items() if k.startswith("f.")]
        return _json(workbench.browse(
            kind=TypeAdapter(ItemKind | None).validate_python(param("kind")),
            decision=TypeAdapter(Decision | None).validate_python(param("decision")),
            waiting=TypeAdapter(bool | None).validate_python(param("waiting")), by=by, where=where, q=param("q", ""),
            version=number("version") if "version" in query else None,
            offset=number("offset", 0), limit=number("limit", 50),
        ))
    if path == "/api/policy":
        return _json(workbench.policy())
    if path == "/api/versions":
        return _json(workbench.versions())
    if path == "/api/diff":
        return _json(workbench.diff(number("from"), number("to")))
    if path == "/api/handoff":
        return _json(workbench.handoff())
    return _json({"say": "Route not found."}, 404)


def handle(
    workbench: Workbench, method: str, path: str, query: Mapping[str, Sequence[str]], body: bytes
) -> tuple[int, dict[str, str], bytes]:
    """One request in, one response out. No socket, so tests call it directly."""
    try:
        if method == "GET":
            return _read(workbench, path, query)
        if method == "POST" and path in ("/api/preview", "/api/commit"):
            change = Change.model_validate_json(body)
            return _json(workbench.preview(change) if path == "/api/preview" else workbench.commit(change))
    except Refused as error:
        return _json(error.refusal, 409)
    except KeyError:
        return _json({"say": "Item or version not found."}, 404)
    except ValidationError as error:
        issue = error.errors(include_input=False, include_url=False)[0]
        field = ".".join(map(str, issue["loc"])) or "request"
        return _json({"say": f"Invalid {field}. {issue['msg']}"}, 422)
    except ValueError as error:
        return _json({"say": str(error)}, 422)
    except NotSaved as error:
        return _json({"say": str(error)}, 500)
    except OSError:
        if method == "GET":
            return _json({"say": "A file could not be read. Try again."}, 500)
        return _json({"say": "The change is saved, but a file could not be written. Send it again."}, 500)
    except RuntimeError as error:
        return _json({"say": f"{error} Start the workbench again."}, 503)
    return _json({"say": "Route not found."}, 404)


def _check_headers(method: str, port: int, headers: Message) -> Response | None:
    """Reject requests for another host and cross-origin form submissions before reading a body."""
    allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
    if port == 80:
        allowed.update(("127.0.0.1", "localhost"))
    hosts = headers.get_all("Host", [])
    if len(hosts) != 1 or hosts[0].lower() not in allowed:
        return _json({"say": "Use the local workbench address."}, 403)
    if method == "POST":
        if len(headers.get_all("Content-Type", [])) != 1 or headers.get_content_type() != "application/json":
            return _json({"say": "Send application/json."}, 415)
        sizes = headers.get_all("Content-Length", [])
        if len(sizes) != 1 or not sizes[0].isdecimal() or len(sizes[0]) > 7 or "Transfer-Encoding" in headers:
            return _json({"say": "Supply a valid Content-Length under 10 MB."}, 400)
    elif method != "GET":
        return _json({"say": "Use GET or POST."}, 405)
    return None


def make_server(workbench: Workbench, port: int = 8765, handle=handle) -> ThreadingHTTPServer:
    """Bind 127.0.0.1. One thread per connection, one request at a time on the workbench."""
    turn = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        timeout = 30
        """An idle connection is dropped. Each connection has its own thread, so it never holds up another."""

        def _request(self) -> Response:
            error = _check_headers(self.command, server.server_port, self.headers)
            if error:
                return error
            size = int(self.headers["Content-Length"]) if self.command == "POST" else 0
            body = self.rfile.read(size) if size else b""
            if len(body) != size:
                return _json({"say": "The request was cut short. Send it again."}, 400)
            try:
                url = urlsplit(self.path)
            except ValueError:
                return _json({"say": "Route not found."}, 404)
            with turn:
                return handle(workbench, self.command, url.path, parse_qs(url.query), body)

        def do_GET(self) -> None:
            try:
                status, headers, data = self._request()
            except Exception as error:  # noqa: BLE001 - the page always gets the JSON envelope
                say = f"The workbench hit an error ({type(error).__name__}). Try again."
                status, headers, data = _json({"say": say}, 500)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = do_TRACE = do_CONNECT = do_GET

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    return server


def serve(workbench: Workbench, port: int = 8765) -> None:
    """Serve the API and the static page on 127.0.0.1 until interrupted."""
    with make_server(workbench, port) as server:
        print(f"Workbench at http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()
