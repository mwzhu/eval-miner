"""Exporters write admitted cases in one consumer's format. The registry maps `export.kind` to one.

`render_input` is the only place a case becomes text a model will see. The leak gate reads it,
and `write` must use it, so what the gate checked is what ships.
"""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import Protocol, Sequence

from pydantic import JsonValue

from evalminer.cases import Admitted, Case
from evalminer.spec import PluginRef, SpecError
from evalminer.timeline import Frozen


class Expected(Frozen):
    """One case from a hand-built set, for `evalminer compare`."""

    episode_id: str
    pin: dict[str, str]
    statements: tuple[str, ...]


class Exporter(Protocol):
    def render_input(self, case: Case) -> str: ...

    def write(
        self, admitted: Sequence[Admitted], out_dir: Path, run_info: dict[str, JsonValue]
    ) -> dict[str, Path]:
        """Write every file into `out_dir`, which exists and is empty. Returns name -> path."""
        ...

    def parse_expected(self, path: Path) -> list[Expected]:
        """Read a hand-built set in this consumer's format."""
        ...


EXPORTERS = {
    "infra_review": "evalminer.exporters.infra_review:InfraReview",
    "case_yaml": "evalminer.exporters.case_yaml:CaseYaml",
    "examples": "evalminer.exporters.examples:Examples",
}


def make_exporter(ref: PluginRef) -> Exporter:
    """Each exporter class is built as `Cls(options: dict[str, JsonValue])`."""
    target = EXPORTERS.get(ref.kind)
    if target is None:
        raise SpecError(f"unknown export kind {ref.kind!r}; known: {sorted(EXPORTERS)}")
    module, name = target.split(":")
    options: dict[str, JsonValue] = dict(ref.options)
    return getattr(import_module(module), name)(options)


def render_template(template: str, case: Case) -> str:
    """Fill a template from the case alone. A claim cannot reach this function."""
    stamp = case.revision_at.isoformat().replace("+00:00", "Z")
    return template.format_map(
        {
            "pin": case.pin,
            "attrs": case.attrs,
            "episode_id": case.episode_id,
            "state_id": case.state_id,
            "revision_at": stamp,
        }
    )
