"""The instructions of one project: studio/said/<id>/. An instruction is a folder, and its state is read from it.

    said.json alone                  queued: it waits for another instruction, or for its turn to start
    a run that is not over           running
    job.json and no result           interrupted: the next start runs it again from job.json
    draft.json                       ready: the model is done. The project says whether the draft changes anything
    error.json or refused.json       failed
    cancelled                        stopped
    dismissed, and no said.json      an offer the expert turned down

said.json is written once and never changed. Landed and undone are not here: a revision's `Meta.landed` says them, so
no file in this folder can disagree with the set. The run of an instruction is a job of `jobs.Jobs` in this folder.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from evalminer.store import Store, write_atomic
from evalminer.studio import jobs
from evalminer.studio.model import Say
from evalminer.studio.sheet import Draft
from evalminer.timeline import Frozen

Phase = Literal["queued", "running", "interrupted", "ready", "failed", "stopped"]
UNFINISHED = ("queued", "running", "interrupted")
"""The model still owes this instruction a result."""
ENDED = ("draft.json", "error.json", "refused.json", "cancelled")
"""The files that say an instruction stopped waiting for the model."""


class Asked(Frozen):
    """One instruction as the expert sent it: said/<id>/said.json."""

    say: Say
    family: str | None = None
    """About one example: the family of the example the expert had open."""
    at: datetime
    n: int
    """The order the instructions were typed in. Instructions about one example run in it."""


class Said:
    """Reads and writes only under `root`."""

    def __init__(self, root: Path, cmd: str | None, cache: Store, limit: float) -> None:
        self._root = root
        self._jobs = jobs.Jobs(root, cmd, cache, limit, exclusive=False)
        self._asked: dict[str, Asked] = {}
        self._drafts: dict[str, tuple[int, Draft]] = {}

    def _folder(self, id: str) -> Path:
        """Raises ValueError for an id that cannot name a folder."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", id):
            raise ValueError("Choose an id of letters, digits, - and _.")
        return self._root / id

    def exists(self, id: str) -> bool:
        """The id is taken: by an instruction, or by an offer the expert turned down.

        A folder alone takes no id: a crash can leave one behind before said.json is in place.
        """
        return self.asked(id) is not None or (self._folder(id) / "dismissed").exists()

    def asked(self, id: str) -> Asked | None:
        if id not in self._asked:
            try:
                self._asked[id] = Asked.model_validate_json((self._folder(id) / "said.json").read_bytes())
            except (OSError, ValueError):
                return None
        return self._asked[id]

    def all(self) -> list[Asked]:
        """Every instruction, in the order they were typed."""
        if not self._root.is_dir():
            return []
        found = [self.asked(folder.name) for folder in self._root.iterdir() if folder.is_dir()]
        return sorted((one for one in found if one is not None), key=lambda one: one.n)

    def add(self, say: Say, family: str | None, at: datetime) -> Asked:
        asked = Asked(say=say, family=family, at=at, n=max((one.n for one in self.all()), default=0) + 1)
        write_atomic(self._folder(say.id) / "said.json", asked.model_dump_json())
        self._asked[say.id] = asked
        return asked

    def phase(self, id: str) -> Phase:
        folder = self._folder(id)
        if (folder / "refused.json").exists():
            return "failed"
        state = self._jobs.phase(id)
        if state is None:
            return "stopped" if (folder / "cancelled").exists() else "queued"
        return "stopped" if state == "cancelled" else state

    def ended(self, id: str) -> datetime | None:
        """When the instruction stopped waiting for the model, or None while it waits or runs.

        The time of the oldest file that says how it ended, so a restart gives the same answer.
        """
        folder = self._folder(id)
        times = [(folder / name).stat().st_mtime for name in ENDED if (folder / name).exists()]
        return datetime.fromtimestamp(min(times), UTC) if times else None

    def start(self, given: jobs.Given) -> None:
        """Run it, or run it again from its saved input. A finished instruction is left as it is."""
        self._jobs.start(given)

    def given(self, id: str) -> jobs.Given:
        return self._jobs.given(id)

    def stop(self, id: str) -> None:
        """Stop an instruction that waits or runs. One that has its result keeps it."""
        folder = self._folder(id)
        if self._jobs.phase(id) is None:
            write_atomic(folder / "cancelled", "")
        else:
            self._jobs.stop(id)

    def refuse(self, id: str, say: str) -> None:
        """The set did not take the result. The sentence says why."""
        write_atomic(self._folder(id) / "refused.json", json.dumps({"error": say}))

    def dismiss(self, id: str) -> None:
        """Take the id of an offer, so the note behind it is offered no more."""
        write_atomic(self._folder(id) / "dismissed", "")

    def forget(self, id: str) -> None:
        write_atomic(self._folder(id) / "forgotten", "")

    def forgotten(self, id: str) -> bool:
        return (self._folder(id) / "forgotten").exists()

    def draft(self, id: str) -> Draft | None:
        path = self._folder(id) / "draft.json"
        try:
            stamp = path.stat().st_mtime_ns
            if self._drafts.get(id, (0, None))[0] != stamp:
                self._drafts[id] = (stamp, Draft.model_validate_json(path.read_bytes()))
        except OSError:
            return None
        return self._drafts[id][1]

    def error(self, id: str) -> str:
        """Why a failed instruction failed, as one sentence."""
        for name in ("refused.json", "error.json"):
            try:
                return json.loads((self._folder(id) / name).read_text())["error"]
            except OSError:
                continue
        return ""

    def progress(self, id: str) -> tuple[int, int, frozenset[str]]:
        """Model calls that ended, the calls planned, and the examples a run through the set still works on."""
        run = self._jobs.live(id)
        return (run.done, run.of, run.at_work) if run else (0, 0, frozenset())

    def close(self) -> None:
        self._jobs.close()
