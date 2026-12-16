"""The model port. An ask is keyed by its content. The answer comes from the cache, a file, or a command.

Nothing here calls a model API. In `batch` mode a person or an agent writes the answer file.
In `exec` mode a command does. In both, the same schema and code checks gate the reply.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any, Callable, Literal, Sequence

from pydantic import BaseModel, ValidationError

from evalminer.store import Store, write_atomic

MAX_ATTEMPTS = 3
MAX_STDERR = 1_000_000
STDERR_TAIL = 4096
"""Bytes of stderr read for the error, enough for its last 300 characters."""


class Rejected(Exception):
    """A reply parsed but failed a code check. The message goes back to the model."""


@dataclass(frozen=True)
class Ask:
    purpose: str
    prompt: str
    reply_model: type[BaseModel]
    check: Callable[[Any], None] | None = field(default=None, compare=False)
    """Raises Rejected. Runs on every candidate reply, including cached ones."""

    @cached_property
    def schema(self) -> dict[str, Any]:
        return self.reply_model.model_json_schema()

    @cached_property
    def key(self) -> str:
        body = {"purpose": self.purpose, "prompt": self.prompt, "schema": self.schema}
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class Pending:
    key: str
    purpose: str
    pending_path: Path
    answer_path: Path
    attempts: int
    previous_error: str | None


@dataclass(frozen=True)
class Failed:
    key: str
    purpose: str
    pending_path: Path
    reason: str


Outcome = BaseModel | Pending | Failed


def _summarize(error: ValidationError) -> str:
    parts = [f"{'.'.join(str(p) for p in e['loc']) or 'reply'}: {e['msg']}" for e in error.errors()[:5]]
    return "; ".join(parts)


def _parse(ask: Ask, text: str) -> tuple[BaseModel | None, str | None]:
    try:
        reply = ask.reply_model.model_validate_json(text)
    except ValidationError as error:
        return None, _summarize(error)
    if ask.check is not None:
        try:
            ask.check(reply)
        except Rejected as error:
            return None, str(error)
    return reply, None


class Oracle:
    def __init__(
        self,
        run_dir: Path,
        *,
        backend: Literal["batch", "exec"] = "batch",
        cmd: str | None = None,
        store: Store,
        timeout: float = 900.0,
        max_output: int | None = None,
        stop: Callable[[], bool] | None = None,
    ) -> None:
        """`max_output` or `stop` turns on the bounded call: the command runs in its own process group, which is
        killed at `timeout` or when `stop()` is true, and a reply over `max_output` bytes is refused."""
        if backend == "exec" and not cmd:
            raise ValueError("the exec backend needs a command")
        self.max_output = max_output
        self.stop = stop
        self.dir = Path(run_dir).resolve() / "llm"
        self.backend = backend
        self.cmd = cmd
        self.store = store
        self.timeout = timeout
        self.pending: dict[str, Pending] = {}
        self.failed: dict[str, Failed] = {}
        self._asked: set[str] = set()

    def ask(self, asks: Sequence[Ask]) -> list[Outcome]:
        """One outcome per ask, in order. Asks with the same key are resolved once."""
        resolved: dict[str, Outcome] = {}
        outcomes: list[Outcome] = []
        for ask in asks:
            if ask.key not in resolved:
                resolved[ask.key] = self._resolve(ask)
            outcomes.append(resolved[ask.key])
        return outcomes

    def prune(self) -> None:
        """Delete pending files this run did not ask for, such as asks from an edited spec."""
        for path in (self.dir / "pending").glob("*.json"):
            if path.stem not in self._asked:
                path.unlink()

    def _resolve(self, ask: Ask) -> Outcome:
        self._asked.add(ask.key)
        cached = self.store.get("llm", ask.key)
        if cached is not None:
            reply, _ = _parse(ask, json.dumps(cached))
            if reply is not None:
                return reply
        outcome = self._batch(ask) if self.backend == "batch" else self._exec(ask)
        if isinstance(outcome, Pending):
            self.pending[ask.key] = outcome
        elif isinstance(outcome, Failed):
            self.failed[ask.key] = outcome
        return outcome

    def _pending_path(self, key: str) -> Path:
        return self.dir / "pending" / f"{key}.json"

    def _answer_path(self, key: str) -> Path:
        return self.dir / "answers" / f"{key}.json"

    def _record(self, key: str) -> tuple[int, str | None]:
        try:
            record = json.loads(self._pending_path(key).read_text())
            return int(record["attempts"]), record["previous_error"]
        except (OSError, ValueError, KeyError):
            return 0, None

    def _save(self, ask: Ask, attempts: int, previous_error: str | None) -> None:
        record = {
            "key": ask.key,
            "purpose": ask.purpose,
            "prompt": ask.prompt,
            "schema": ask.schema,
            "answer_path": str(self._answer_path(ask.key)),
            "previous_error": previous_error,
            "attempts": attempts,
        }
        write_atomic(self._pending_path(ask.key), json.dumps(record, indent=2))

    def _accept(self, ask: Ask, reply: BaseModel) -> BaseModel:
        self.store.put("llm", ask.key, reply.model_dump(mode="json"))
        self._pending_path(ask.key).unlink(missing_ok=True)
        return reply

    def _wait(self, ask: Ask, attempts: int, previous_error: str | None) -> Pending | Failed:
        path = self._pending_path(ask.key)
        if attempts >= MAX_ATTEMPTS:
            return Failed(ask.key, ask.purpose, path, previous_error or "rejected")
        return Pending(ask.key, ask.purpose, path, self._answer_path(ask.key), attempts, previous_error)

    def _park(self, key: str, attempts: int, content: bytes) -> None:
        path = self.dir / "rejected" / f"{key}.{attempts}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def _batch(self, ask: Ask) -> Outcome:
        attempts, previous = self._record(ask.key)
        answer = self._answer_path(ask.key)
        if answer.exists():
            content = answer.read_bytes()
            reply, error = _parse(ask, content.decode(errors="replace"))
            if reply is not None:
                answer.unlink()
                return self._accept(ask, reply)
            attempts, previous = attempts + 1, error
            self._park(ask.key, attempts, content)
            answer.unlink()
            self._save(ask, attempts, previous)
        elif not self._pending_path(ask.key).exists():
            self._save(ask, 0, None)
        return self._wait(ask, attempts, previous)

    def _exec(self, ask: Ask) -> Outcome:
        attempts, previous = self._record(ask.key)
        while attempts < MAX_ATTEMPTS and not (self.stop is not None and self.stop()):
            request = {
                "key": ask.key,
                "purpose": ask.purpose,
                "prompt": ask.prompt,
                "schema": ask.schema,
                "previous_error": previous,
                "attempts": attempts,
            }
            text, error = self._call(json.dumps(request))
            if error is None:
                reply, error = _parse(ask, text)
                if reply is not None:
                    return self._accept(ask, reply)
            attempts, previous = attempts + 1, error
            self._park(ask.key, attempts, text.encode())
            self._save(ask, attempts, previous)
        return self._wait(ask, attempts, previous)

    def _call(self, request: str) -> tuple[str, str | None]:
        assert self.cmd is not None
        if self.max_output is not None or self.stop is not None:
            return self._bounded(request)
        try:
            done = subprocess.run(
                shlex.split(self.cmd), input=request, capture_output=True, text=True, timeout=self.timeout
            )
        except subprocess.TimeoutExpired:
            return "", f"command timed out after {self.timeout:g}s"
        if done.returncode != 0:
            return done.stdout, f"command exited {done.returncode}: {done.stderr.strip()[-300:]}"
        return done.stdout, None

    def _bounded(self, request: str) -> tuple[str, str | None]:
        """Files stand in for pipes, so a command that writes without end cannot fill memory or block the wait."""
        assert self.cmd is not None
        with tempfile.TemporaryFile() as given, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            given.write(request.encode())
            given.seek(0)
            proc = subprocess.Popen(shlex.split(self.cmd), stdin=given, stdout=out, stderr=err, start_new_session=True)
            deadline = time.monotonic() + self.timeout
            error = None
            try:
                while error is None and proc.poll() is None:
                    if self.stop is not None and self.stop():
                        error = "the call was cancelled"
                    elif time.monotonic() >= deadline:
                        error = f"command timed out after {self.timeout:g}s"
                    elif self.max_output is not None and os.fstat(out.fileno()).st_size > self.max_output:
                        error = f"the reply is over {self.max_output} bytes"
                    elif os.fstat(err.fileno()).st_size > MAX_STDERR:
                        error = f"the command wrote over {MAX_STDERR} bytes to stderr"
                    else:
                        time.sleep(0.02)
            finally:
                # Also after a normal exit: a child the command started is still in the group.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    # The group is already empty. macOS answers EPERM for a group that holds only a zombie.
                    pass
                proc.wait()
            if error is not None:
                return "", error
            out.seek(0)
            raw = out.read() if self.max_output is None else out.read(self.max_output + 1)
            if self.max_output is not None and len(raw) > self.max_output:
                return "", f"the reply is over {self.max_output} bytes"
            text = raw.decode(errors="replace")
            if proc.returncode != 0:
                err.seek(max(0, os.fstat(err.fileno()).st_size - STDERR_TAIL))
                return text, f"command exited {proc.returncode}: {err.read().decode(errors='replace').strip()[-300:]}"
            return text, None
