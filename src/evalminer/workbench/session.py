"""One locked workbench. The append-only log is the source of truth for every version."""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO, Collection, Sequence

import yaml

from evalminer.exporters import make_exporter
from evalminer.run import DEFAULT_CACHE
from evalminer.store import write_atomic
from evalminer.workbench import core
from evalminer.workbench.model import (
    Batch,
    Card,
    Change,
    Decision,
    Diff,
    Entry,
    ExportInfo,
    Handoff,
    ItemKey,
    ItemKind,
    Page,
    Policy,
    Pool,
    Receipt,
    Refusal,
    Refused,
    StateView,
    Term,
    VersionInfo,
)
from evalminer.workbench.pool import build_pool, fingerprint, load_pool


NO_FULL_SYNC = (errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL, errno.ENOTTY)
"""What a file system answers when it has no full flush. Any other error is a failed flush."""


def _sync(file: BinaryIO) -> None:
    """Flush to the drive. On macOS a plain fsync stops at the drive cache."""
    file.flush()
    full = getattr(fcntl, "F_FULLFSYNC", None)
    if full is not None:
        try:
            fcntl.fcntl(file.fileno(), full)
            return
        except OSError as error:
            if error.errno not in NO_FULL_SYNC:
                raise
    os.fsync(file.fileno())


def _read_log(path: Path, problems: list[str]) -> tuple[list[Entry], str]:
    """Only a trailing fragment without a newline can be discarded."""
    if not path.exists():
        return [], ""
    entries = []
    prev = ""
    with path.open("r+b") as log:
        while line := log.readline():
            seq = len(entries) + 1
            if not line.endswith(b"\n"):
                torn = path.with_suffix(".torn")
                with torn.open("ab") as out:
                    out.write(line + b"\n")
                    _sync(out)
                log.truncate(log.tell() - len(line))
                _sync(log)
                problems.append(f"Moved a torn final log line to {torn.name} before entry {seq}.")
                break
            try:
                entry = Entry.model_validate_json(line)
            except ValueError as error:
                raise ValueError(f"Invalid workbench log entry at seq {seq}: {error}") from error
            if entry.seq != seq or entry.prev != prev:
                raise ValueError(f"Broken workbench log chain at seq {seq}")
            entries.append(entry)
            prev = hashlib.sha256(line).hexdigest()
    return entries, prev


def _close(file: BinaryIO) -> None:
    file.close()


class NotSaved(Exception):
    """The change is not known to be in the log. The message says whether it is out for certain."""


def _hashes(folder: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir()) if p.is_file()}


def _export_info(directory: Path, pool: Pool, state: core.State) -> ExportInfo:
    """What the export of a version holds, read from its folder. Writes nothing."""
    cases = core.admitted(pool, state)
    target = directory / "exports" / f"v{state.version}"
    files = {p.name: str(p) for p in sorted(target.iterdir()) if p.is_file()} if target.is_dir() else {}
    return ExportInfo(dir=str(target), files=files, cases=len(cases), claims=core.health(pool, state).claims_in,
                      listed=sum(len(c.claims) for c in cases))


def _discard_export(directory: Path, version: int) -> None:
    """Remove the export of a change that was not saved. Start-up writes it again when the log does hold it."""
    target = directory / "exports" / f"v{version}"
    with contextlib.suppress(OSError):
        target.with_name(target.name + ".json").unlink(missing_ok=True)
    shutil.rmtree(target, ignore_errors=True)


def _export(directory: Path, pool: Pool, state: core.State) -> ExportInfo:
    """Publish a version in a single rename, including on retry after a crash.

    A folder is reused only when the record beside it names this dataset digest, these export settings and the
    sha256 of every file now in the folder. Any other folder is written again, so an export always matches the log.
    The old record goes before the new files arrive, so a record never stands beside files it does not describe.
    """
    cases = core.admitted(pool, state)
    spec = pool.spec
    target = directory / "exports" / f"v{state.version}"
    record = target.with_name(target.name + ".json")
    target.parent.mkdir(exist_ok=True)
    info = {"spec": spec.name, "spec_version": spec.version, "cases": len(cases),
            "workbench_version": state.version, "digest": state.digest}
    stamp = {"digest": state.digest, "export": spec.export.model_dump(mode="json"), "info": info}
    try:
        intact = json.loads(record.read_text()) == {**stamp, "files": _hashes(target)}
    except (OSError, ValueError):
        intact = False
    if not intact:
        scratch = Path(tempfile.mkdtemp(dir=target.parent))
        try:
            made = make_exporter(spec.export).write(cases, scratch, info)
            written = _hashes(scratch)
            if set(written) != {Path(p).name for p in made.values()}:
                raise OSError("the export folder does not hold the files the exporter wrote")
            record.unlink(missing_ok=True)
            if target.exists():
                shutil.rmtree(target)
            scratch.rename(target)
            write_atomic(record, json.dumps({**stamp, "files": written}, sort_keys=True))
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
    return _export_info(directory, pool, state)


def _write_handoff(directory: Path, pool: Pool, state: core.State, handoff: Handoff) -> None:
    """Project the latest requests and waiting judgements without changing the locked spec."""
    if handoff.spec_next:
        spec = pool.spec.model_dump(mode="json")
        spec["version"] += 1
        spec["actors"].update(handoff.actors)
        write_atomic(Path(handoff.spec_next), yaml.safe_dump(spec, sort_keys=False, allow_unicode=True))
    lines = ["# Mining handoff", "", f"Dataset version {state.version}", "", "## Waiting for the miner"]
    for ruling in handoff.rulings:
        lines.extend(["", f"### {ruling.heading}", "", ruling.item, "", f"Miner reason — {ruling.mined_why}",
                      "", ruling.text])
    lines.extend(["", "## Actor changes", ""])
    lines.extend(f"- {actor} → {kind}" for actor, kind in handoff.actors.items())
    lines.extend(["", "## Notes"])
    for request in state.requests:
        if request.kind == "note":
            lines.extend(["", request.text])
            if request.about in pool.items:
                item = pool.items[request.about]
                lines.extend(["", item.key, ", ".join(f"{k} is {v}" for k, v in item.facets.items())])
    lines.extend(["", "## Run the miner", "", "```sh", handoff.command, "```", ""])
    write_atomic(directory / "handoff/HANDOFF.md", "\n".join(lines))


def _summary(change: Change) -> str:
    parts = []
    for count, noun in ((len(change.judgements), "judgement"), (len(change.add_rules), "new rule"),
                        (len(change.retire_rules), "retired rule"), (len(change.requests), "request")):
        if count:
            parts.append(f"{count} {noun}" + ("s" if count != 1 else ""))
    if change.rebase:
        parts.append("Rebased on the new run")
    if change.export:
        parts.append("Exported")
    return ", ".join(parts)


class Workbench:
    """Holds the pool and the folded state. One write method: `commit`."""

    def __init__(self, run_dir: Path, reviewer: str, lock: BinaryIO, pool: Pool, entries: list[Entry],
                 problems: list[str], prev: str, cache_dir: Path | None):
        self._run = run_dir
        self._dir = run_dir / "workbench"
        self._lock = lock
        self._reviewer = reviewer
        self._cache_dir = cache_dir
        self._problems = problems
        self._handoff_problem: tuple[str, ...] = ()
        self._latest = pool.fingerprint
        self._pools = {pool.fingerprint: pool}
        for entry in entries:
            for name in (entry.fingerprint, entry.change.rebase):
                if name and name not in self._pools:
                    self._pools[name] = load_pool(run_dir, name)
        original = entries[0].fingerprint if entries else None
        self._states = [core.genesis(self._pools[original or self._latest])]
        self._versions = [0]
        self._entries: list[Entry] = []
        self._ids: dict[str, int] = {}
        self._receipts: dict[str, Receipt] = {}
        self._shown: dict[ItemKey, str] = {}
        self._stopped = False
        self._prev = prev
        for entry in entries:
            if entry.change.id in self._ids:
                raise ValueError(f"Duplicate change id at seq {entry.seq}")
            if entry.fingerprint and entry.fingerprint != self._current.fingerprint:
                raise ValueError(f"Run fingerprint changed at seq {entry.seq}. Rebase the run before reviewing.")
            try:
                after = core.step(self._pools.__getitem__, self._current, entry)
            except Refused as error:
                raise ValueError(f"Refused workbench log entry at seq {entry.seq}: {error}") from error
            self._record(entry, after)

    def _record(self, entry: Entry, state: core.State) -> None:
        self._entries.append(entry)
        self._ids[entry.change.id] = entry.seq
        self._states.append(state)
        if state.version == len(self._versions):
            self._versions.append(entry.seq)

    @property
    def _current(self) -> core.State:
        return self._states[-1]

    @property
    def _pool(self) -> Pool:
        return self._pools[self._current.fingerprint]

    @property
    def seq(self) -> int:
        return self._current.seq

    @property
    def version(self) -> int:
        return self._current.version

    @property
    def digest(self) -> str:
        return self._current.digest

    def history(self) -> list[Entry]:
        """Every log entry, oldest first."""
        return list(self._entries)

    def state(self) -> StateView:
        pool = self._pool
        rebase = None
        problems = [*pool.problems, *self._problems, *self._handoff_problem]
        if self._latest != pool.fingerprint:
            change = Change(id="preview-rebase", base=self.seq, rebase=self._latest)
            rebase = self.preview(change).model_copy(update={"rebase": self._latest})
            problems.extend(self._pools[self._latest].problems)
        return StateView(run=str(self._run), spec_name=pool.spec.name, reviewer=self._reviewer, seq=self.seq,
                         version=self.version, health=core.health(pool, self._current), facets=pool.facets,
                         funnel=pool.funnel, problems=problems, rebase=rebase)

    def batch(self, k: int = 5, passed: Collection[ItemKey] = ()) -> Batch:
        """The next cards. Remembers the lane each part was served in, so a later judgement is stamped with it.

        `passed` holds cards the reviewer skipped for now. When nothing else is left, the queue starts again.
        """
        batch = core.next_batch(self._pool, self._current, k, frozenset(passed))
        if passed and not batch.cards:
            batch = core.next_batch(self._pool, self._current, k)
        self._shown.update({part.key: c.lane for c in batch.cards for part in c.parts})
        return batch

    def card(self, key: ItemKey) -> Card:
        return core.card(self._pool, self._current, key)

    def _at(self, version: int) -> core.State:
        if version < 0 or version >= len(self._versions):
            raise KeyError(f"Unknown version {version}")
        return self._states[self._versions[version]]

    def browse(
        self,
        *,
        kind: ItemKind | None = None,
        decision: Decision | None = None,
        by: str | None = None,
        waiting: bool | None = None,
        where: Sequence[Term] = (),
        q: str = "",
        version: int | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> Page:
        state = self._at(version) if version is not None else self._current
        return core.browse(self._pools[state.fingerprint], state, kind=kind, decision=decision, by=by,
                           waiting=waiting, where=where, q=q, offset=offset, limit=limit)

    def _available(self, name: str) -> Pool:
        if name not in (self._current.fingerprint, self._latest):
            raise KeyError(name)
        return self._pools[name]

    def preview(self, change: Change) -> Diff:
        """What `commit` would do with this change, including for a change id that was already used."""
        if change.id in self._ids:
            seq = self._ids[change.id]
            if self._entries[seq - 1].change == change:
                return self._receipt(seq).diff
            refusal = Refusal(reason="stale", say="Refresh the workbench and review this change again.")
            return core.compare(self._pool, self._current, self._current).model_copy(update={"refused": refusal})
        return core.preview(self._available, self._current, change, self._stamp(change))

    def _stamp(self, change: Change) -> Entry:
        now = core.next_batch(self._pool, self._current)
        shown = {part.key: c.lane for c in now.cards for part in c.parts} | self._shown
        lanes = {j.item: shown.get(j.item, "direct") for j in change.judgements}
        mixed = len(set(lanes.values())) > 1
        return Entry(seq=self.seq + 1, at=datetime.now(UTC), reviewer=self._reviewer, on_version=self.version,
                     lane="direct" if mixed else next(iter(lanes.values()), "direct"),
                     lanes=lanes if mixed else {}, change=change, prev=self._prev, fingerprint=self._current.fingerprint)

    def _exported(self, seq: int, repair: bool) -> ExportInfo:
        """The export a change made. A commit checks the folder and repairs it. A preview writes nothing.

        The folder of a version always holds its newest export, so a retry of an older one never puts older files back.
        """
        state = self._states[seq]
        if repair:
            newest = [self._states[e.seq] for e in self._entries
                      if e.change.export and self._states[e.seq].version == state.version][-1]
            _export(self._dir, self._pools[newest.fingerprint], newest)
        return _export_info(self._dir, self._pools[state.fingerprint], state)

    def _receipt(self, seq: int, repair: bool = False) -> Receipt:
        entry = self._entries[seq - 1]
        change = entry.change
        before, after = self._states[seq - 1], self._states[seq]
        pool = self._pools[after.fingerprint]
        if change.id in self._receipts:
            receipt = self._receipts[change.id]
            return receipt.model_copy(update={"export": self._exported(seq, repair)}) if change.export else receipt
        diff = core.compare_pools(self._pools[before.fingerprint], before, pool, after)
        changed = {f.key for f in diff.flips}
        suggestions = {}
        for j in change.judgements:
            if j.item in changed and (j.decision == "out" or j.edits):
                for proposal in core.suggest(pool, after, [j.item], j.reasons):
                    rules = tuple((r.kind, r.when, r.effect, tuple(sorted(r.edits.items())))
                                  for r in proposal.change.add_rules)
                    suggestions.setdefault(rules, proposal)
        receipt = Receipt(seq=seq, version=after.version, diff=diff, suggestions=list(suggestions.values()),
                          contests=core.policy(pool, after).contests if after.contested else (),
                          export=self._exported(seq, repair) if change.export else None,
                          health=core.health(pool, after))
        self._receipts[change.id] = receipt
        return receipt

    def commit(self, change: Change) -> Receipt:
        """Stamp an Entry, `core.step`, append, fsync, then write export or hand-off files. Raises Refused."""
        if self._stopped or self._lock.closed:
            raise RuntimeError("The workbench is closed.")
        if change.id in self._ids:
            seq = self._ids[change.id]
            if self._entries[seq - 1].change != change:
                raise Refused(Refusal(reason="stale", say="Refresh the workbench and review this change again."))
            if seq == self.seq and change.id not in self._receipts:
                self._handoff_files(self._current)
            return self._receipt(seq, repair=True)
        entry = self._stamp(change)
        after = core.step(self._available, self._current, entry)
        if change.export:
            try:
                _export(self._dir, self._pools[after.fingerprint], after)
            except OSError as error:
                raise NotSaved(f"The export could not be written, so nothing was saved: {error}") from error
        line = (entry.model_dump_json() + "\n").encode()
        path = self._dir / "log.jsonl"
        unsaved = "The change was not saved: {}. Stop the workbench and start it again."
        try:
            if not path.exists() or not path.stat().st_size:
                path.touch()
                folder = os.open(self._dir, os.O_RDONLY)
                try:
                    os.fsync(folder)
                finally:
                    os.close(folder)
            size = path.stat().st_size
            # Unbuffered, so a failed write leaves nothing behind for close() to write after the truncation.
            log = path.open("ab", buffering=0)
        except OSError as error:
            self._stop(after if change.export else None)
            raise NotSaved(unsaved.format(error)) from error
        try:
            if log.write(line) != len(line):
                raise OSError("the log line was cut short")
            _sync(log)
        except OSError as error:
            try:
                os.ftruncate(log.fileno(), size)
                _sync(log)
            except OSError:
                unsaved = ("The change may or may not have been saved: {}. Stop the workbench and start it "
                           "again to see which.")
            self._stop(after if change.export else None)
            raise NotSaved(unsaved.format(error)) from error
        finally:
            # The line is synced or cut back by now. A close that fails changes neither.
            with contextlib.suppress(OSError):
                _close(log)
        self._prev = hashlib.sha256(line).hexdigest()
        self._record(entry, after)
        for j in change.judgements:
            self._shown.pop(j.item, None)
        self._handoff_files(after)
        return self._receipt(entry.seq, repair=True)

    def _handoff_files(self, state: core.State) -> None:
        """Write the hand-off. A failure is one standing problem that the next successful write clears."""
        try:
            _write_handoff(self._dir, self._pool, state, self.handoff())
            self._handoff_problem = ()
        except OSError as error:
            self._handoff_problem = (f"The hand-off files could not be written: {error}",)

    def reconcile(self) -> None:
        """Make the export and hand-off files match the log: write what a crash left out, remove what it left behind."""
        newest = {self._states[e.seq].version: self._states[e.seq] for e in self._entries if e.change.export}
        exports = self._dir / "exports"
        for path in sorted(exports.iterdir()) if exports.is_dir() else ():
            named = re.fullmatch(r"v(\d+)(\.json)?", path.name)
            if named and int(named[1]) not in newest:
                try:
                    shutil.rmtree(path) if path.is_dir() else path.unlink()
                except OSError as error:
                    self._problems.append(f"Export v{named[1]} is not in the log and could not be removed: {error}")
        for state in newest.values():
            try:
                _export(self._dir, self._pools[state.fingerprint], state)
            except (OSError, ValueError, Refused) as error:
                self._problems.append(f"Export v{state.version} could not be written again: {error}")
        if self._entries:
            self._handoff_files(self._current)

    def policy(self) -> Policy:
        return core.policy(self._pool, self._current)

    def versions(self) -> list[VersionInfo]:
        versions = []
        for seq in self._versions:
            state = self._states[seq]
            health = core.health(self._pools[state.fingerprint], state)
            e = self._entries[seq - 1] if seq else None
            versions.append(VersionInfo(version=state.version, seq=seq, at=e.at if e else None,
                                        reviewer=e.reviewer if e else "", summary=_summary(e.change) if e else "Mined set",
                                        cases_in=health.cases_in, claims_in=health.claims_in, trust=health.trust))
        return versions

    def diff(self, from_version: int, to_version: int) -> Diff:
        before, after = self._at(from_version), self._at(to_version)
        return core.compare_pools(self._pools[before.fingerprint], before, self._pools[after.fingerprint], after)

    def handoff(self) -> Handoff:
        handoff = core.handoff(self._pool, self._current)
        spec = self._dir / "handoff/spec.next.yaml" if handoff.actors else self._run / "spec.lock.yaml"
        command = ["evalminer", "run", str(spec), "--run-dir", str(self._run)]
        if self._cache_dir:
            command.extend(["--cache", str(self._cache_dir)])
        return handoff.model_copy(update={"spec_next": str(spec) if handoff.actors else None,
                                          "command": shlex.join(command)})

    def _stop(self, exported: core.State | None) -> None:
        """After a write that failed, take no more changes. A lock that does not close cannot hide the failure.

        The export of the failed change goes too. An earlier export of that version, which the log holds, stays or
        comes back. Start-up does both again, so a clean-up that fails here is not final.
        """
        self._stopped = True
        if exported:
            logged = [self._states[e.seq] for e in self._entries
                      if e.change.export and self._states[e.seq].version == exported.version]
            with contextlib.suppress(OSError, ValueError, Refused):
                if logged:
                    _export(self._dir, self._pools[logged[-1].fingerprint], logged[-1])
                else:
                    _discard_export(self._dir, exported.version)
        with contextlib.suppress(OSError):
            self.close()

    def close(self) -> None:
        _close(self._lock)


def open_workbench(run_dir: Path, reviewer: str, cache_dir: Path | None = None) -> Workbench:
    """Take the lock, build or load the pool, fold `core.step` over log.jsonl. Raises on a refused line."""
    run_dir = Path(run_dir).resolve()
    directory = run_dir / "workbench"
    directory.mkdir(exist_ok=True)
    lock = (directory / ".lock").open("a+b")
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError(f"Another workbench already holds the lock for {run_dir}") from error
        problems = []
        entries, prev = _read_log(directory / "log.jsonl", problems)
        stamp = fingerprint(run_dir)
        cache = cache_dir.expanduser() if cache_dir else DEFAULT_CACHE
        try:
            pool = load_pool(run_dir, stamp)
            if pool.problems and not entries:
                pool = build_pool(run_dir, cache, rebuild=True)
        except FileNotFoundError:
            pool = build_pool(run_dir, cache)
        workbench = Workbench(run_dir, reviewer, lock, pool, entries, problems, prev, cache_dir)
        workbench.reconcile()
        return workbench
    except BaseException:
        lock.close()
        raise
