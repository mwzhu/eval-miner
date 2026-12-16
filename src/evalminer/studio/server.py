"""The studio's routes on 127.0.0.1. JSON to model types and back, no logic.

Every route of the engine is reachable under /p/<id> and answered by `workbench.server.handle`, with the project's
lock held, so a request never meets a workbench that an offer is reopening. The project sees a commit first and
refuses one that moves to a proposed version without the proposal's change.

A landing of the stream (an edit, the result of an instruction, an undo) makes one change. `_commit` sends it the way
the page sends one: past `Project.admit`, to the engine's own commit route. So the studio never writes the log.

The project is told how the engine answered a commit of the page (`Project.answered`). The engine can write the log
line and still fail, and the project then reads the log again.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from functools import partial
from typing import TypeVar
from urllib.parse import quote, unquote

from pydantic import BaseModel, ValidationError

from evalminer.studio.model import Edit, JobRequest, NewProject, Offer, Plan, Say, Undo, Upload
from evalminer.studio.project import Problem, Project, Studio, Unsure
from evalminer.workbench import server as engine
from evalminer.workbench.server import Response

_json, _static = engine._json, engine._static
T = TypeVar("T", bound=BaseModel)


def _redirect(to: str) -> Response:
    return 302, {"Location": to, "Cache-Control": "no-store", "Content-Length": "0"}, b""


def _parse(kind: type[T], body: bytes) -> T:
    """The request body as a contract type. Only this can answer 422 for a field: any later validation error is a bug."""
    try:
        return kind.model_validate_json(body)
    except ValidationError as error:
        issue = error.errors(include_input=False, include_url=False)[0]
        field = ".".join(map(str, issue["loc"])) or "request"
        raise Problem(f"Invalid {field}. {issue['msg'].removeprefix('Value error, ')}", 422) from None


def _commit(project: Project, change: BaseModel) -> tuple[int, bytes]:
    """Send a landing's change as the page would. The status and the body of the engine's answer."""
    body = change.model_dump_json().encode()
    project.admit(body, partial(_commit, project))
    status, _, answer = engine.handle(project.workbench, "POST", "/api/commit", {}, body)
    return status, answer


def _studio(project: Project, method: str, path: str, body: bytes) -> Response | None:
    """A route under /p/<id>/api/studio, or None."""
    if method == "GET":
        if path == "/api/studio/stream":
            return _json(project.stream())
        return _json(project.view()) if path == "/api/studio" else None
    commit = partial(_commit, project)
    if path == "/api/studio/edit":
        return _json(project.edit(_parse(Edit, body), commit))
    if path == "/api/studio/say":
        return _json(project.say(_parse(Say, body), commit), 202)
    if path == "/api/studio/land":
        return _json(project.land(commit))
    if path == "/api/studio/undo":
        return _json(project.undo(_parse(Undo, body), commit))
    stop = re.fullmatch(r"/api/studio/said/([^/]+)/stop", path)
    if stop:
        return _json(project.stop(unquote(stop[1])))
    forget = re.fullmatch(r"/api/studio/prefs/([^/]+)/forget", path)
    if forget:
        return _json(project.forget(unquote(forget[1])))
    if path == "/api/studio/files":
        return _json(project.add_file(_parse(Upload, body)))
    if path == "/api/studio/plan":
        return _json(project.set_plan(_parse(Plan, body)))
    if path == "/api/studio/jobs":
        return _json(project.start(_parse(JobRequest, body)), 202)
    if path == "/api/studio/proposal":
        return _json(project.offer(_parse(Offer, body)))
    remove = re.fullmatch(r"/api/studio/files/([^/]+)/remove", path)
    if remove:
        return _json(project.remove_file(unquote(remove[1])))
    cancel = re.fullmatch(r"/api/studio/jobs/([^/]+)/cancel", path)
    return _json(project.cancel(unquote(cancel[1]))) if cancel else None


def _route(studio: Studio, method: str, path: str, query: Mapping[str, Sequence[str]], body: bytes) -> Response:
    if method == "GET" and path == "/":
        return _static("/static/studio.html")
    if method == "GET" and path.startswith("/static/"):
        return _static(path)
    if method == "GET" and path == "/api/home":
        return _json(studio.home())
    if method == "POST" and path == "/api/projects":
        return _json(studio.create(_parse(NewProject, body)))
    found = re.fullmatch(r"/p/([^/]+)(/.*)?", path)
    if not found:
        return _json({"say": "Route not found."}, 404)
    try:
        project = studio.project(unquote(found[1]))
    except KeyError:
        return _json({"say": "There is no eval set with this address."}, 404)
    rest = found[2]
    if rest is None:
        return _redirect(f"{path}/") if method == "GET" else _json({"say": "Route not found."}, 404)
    with project.lock:
        if rest.startswith("/api/studio"):
            answer = _studio(project, method, rest, body)
            return answer or _json({"say": "Route not found."}, 404)
        if method == "POST" and rest == "/api/commit":
            project.admit(body, partial(_commit, project))
        # Read after `admit`: it may finish a landing, and a landing the engine refuses opens a new workbench.
        workbench = project.workbench
        if workbench is None:
            if method == "GET" and rest == "/":
                return _redirect(f"/#p={quote(project.id)}")
            return _json({"say": "This eval set has no examples yet."}, 404)
        answer = None
        try:
            answer = engine.handle(workbench, method, rest, query, body)
            return answer
        finally:
            if method == "POST" and rest == "/api/commit":
                project.answered(answer[0] if answer else None)


def handle(studio: Studio, method: str, path: str, query: Mapping[str, Sequence[str]], body: bytes) -> Response:
    """One request in, one response out. No socket, so tests call it directly."""
    try:
        return _route(studio, method, path, query, body)
    except Problem as error:
        return _json({"say": error.say}, error.status)
    except Unsure as error:
        return _json({"say": error.say}, 500)
    except KeyError:
        return _json({"say": "Job not found."}, 404)
    except OSError:
        return _json({"say": "A file could not be read or written. Try again."}, 500)
    except RuntimeError as error:
        return _json({"say": f"{error} Start the studio again."}, 503)


def serve(studio: Studio, port: int = 8765) -> None:
    """Serve the studio and every project's workbench on 127.0.0.1 until interrupted."""
    with engine.make_server(studio, port, handle=handle) as server:
        print(f"Studio at http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()
