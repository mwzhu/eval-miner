"""A source that reads episodes from a file with one Episode JSON object per line."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from pydantic import JsonValue

from evalminer.spec import SpecError
from evalminer.timeline import Episode, State


class TimelineJsonl:
    def __init__(self, options: dict[str, JsonValue], cache_dir: Path) -> None:
        path = options.get("path")
        if not isinstance(path, str):
            raise SpecError("timeline_jsonl needs options.path")
        self._path = Path(path).expanduser()
        self._episodes: dict[str, Episode] | None = None

    def _all(self) -> dict[str, Episode]:
        if self._episodes is None:
            loaded: dict[str, Episode] = {}
            for line in self._path.read_text().splitlines():
                if not line.strip():
                    continue
                episode = Episode.model_validate_json(line)
                if episode.id in loaded:
                    raise ValueError(f"{self._path}: duplicate episode id {episode.id}")
                loaded[episode.id] = episode
            self._episodes = loaded
        return self._episodes

    def discover(self) -> list[str]:
        return [e.id for e in self._all().values() if e.terminal is not None]

    def load(self, episode_id: str) -> Episode:
        return self._all()[episode_id]

    def pin(self, episode: Episode, state: State) -> dict[str, str]:
        return {"episode_id": episode.id, "state_id": state.id}

    def material(self, episode: Episode, state: State, units: Sequence[str]) -> dict[str, str]:
        upto = [s for s in episode.states if s.ordinal <= state.ordinal]
        wanted = list(units) or list(dict.fromkeys(u for s in upto for u in s.changes))
        return {unit: "".join(s.changes.get(unit, "") for s in upto) for unit in wanted}
