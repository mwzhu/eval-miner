"""Sources turn a system's history into episodes. The registry maps a spec's `source.kind` to one."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import Protocol, Sequence

from pydantic import JsonValue

from evalminer.spec import PluginRef, SpecError
from evalminer.timeline import Episode, State


class Unpinnable(Exception):
    """The source cannot give coordinates that reproduce this state."""


class Source(Protocol):
    def discover(self) -> list[str]:
        """Episode ids in a stable order. Only episodes that have ended."""
        ...

    def load(self, episode_id: str) -> Episode: ...

    def pin(self, episode: Episode, state: State) -> dict[str, str]:
        """Coordinates that reproduce the input at `state`. Raises Unpinnable."""
        ...

    def material(self, episode: Episode, state: State, units: Sequence[str]) -> dict[str, str]:
        """unit -> the cumulative change in that unit as of `state`, for the gates. Bounded.

        No `units` means every unit changed up to `state`.
        """
        ...


SOURCES = {
    "github_pulls": "evalminer.sources.github:GithubPulls",
    "timeline_jsonl": "evalminer.sources.timeline_jsonl:TimelineJsonl",
}


def _offline(endpoint: str, fields: object) -> None:
    raise FileNotFoundError(f"offline cache miss for {endpoint}")


def make_source(ref: PluginRef, cache_dir: Path, *, offline: bool = False) -> Source:
    """Each source class is built as `Cls(options: dict[str, JsonValue], cache_dir: Path)`."""
    target = SOURCES.get(ref.kind)
    if target is None:
        raise SpecError(f"unknown source kind {ref.kind!r}; known: {sorted(SOURCES)}")
    module, name = target.split(":")
    options: dict[str, JsonValue] = dict(ref.options)
    source = getattr(import_module(module), name)
    if offline and ref.kind != "timeline_jsonl":
        return source(options, cache_dir, fetch=_offline)
    return source(options, cache_dir)
