"""The infra review eval app's format: answer-free `cases.jsonl`, grader-only `labels.json`, `manifest.json`.

The consumer's `curate` refuses a bad export after the whole run is done. The models below hold
the same rules, so a refusal comes from here, names the case, and happens before anything is
written. Error text carries field paths and messages only, never the mined values.
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal, Sequence

from pydantic import (
    AfterValidator,
    BaseModel,
    Field,
    JsonValue,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from evalminer.cases import Admitted, Case, Finding
from evalminer.exporters import Expected, render_template
from evalminer.spec import SpecError
from evalminer.timeline import Frozen

ANSWER_KEYS = frozenset(
    {"labels", "targets", "references", "gold", "answers", "assessment", "corrective_action"}
)


def _non_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    return value


def _full_sha(value: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{40}", value):
        raise ValueError("must be 40 lowercase hex characters")
    return value


def _aware_timestamp(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("must be an ISO 8601 timestamp") from None
    if parsed.utcoffset() is None:
        raise ValueError("must carry a timezone")
    return value


NonBlank = Annotated[str, AfterValidator(_non_blank)]
Sha = Annotated[str, AfterValidator(_full_sha)]
Timestamp = Annotated[str, AfterValidator(_aware_timestamp)]


class InfraReviewOptions(Frozen):
    input_template: NonBlank
    areas: tuple[NonBlank, ...] = Field(min_length=1)
    context_tier: NonBlank
    readiness: NonBlank
    control_source_label: NonBlank


class _Repository(Frozen):
    repo: NonBlank
    head_sha: Sha
    base_sha: Sha


class _Input(Frozen):
    text: NonBlank
    repository: _Repository


class _Metadata(Frozen):
    areas: tuple[NonBlank, ...] = Field(min_length=1)
    context_tier: NonBlank
    source_labels: tuple[NonBlank, ...] = Field(min_length=1)
    family_id: NonBlank
    revision_at: Timestamp
    readiness: NonBlank

    @model_validator(mode="before")
    @classmethod
    def _answer_free(cls, data: object) -> object:
        if isinstance(data, dict):
            leaked = sorted(ANSWER_KEYS.intersection(data))
            if leaked:
                raise ValueError(f"grader fields {leaked} belong in labels.json, not metadata")
        return data


class _CaseLine(Frozen):
    id: NonBlank
    input: _Input
    metadata: _Metadata


class _Target(Frozen):
    id: NonBlank
    kind: Literal["reference"] = "reference"
    resolution: Literal["resolved"] = "resolved"
    statement: NonBlank
    evidence_url: NonBlank | None = None
    label_source: NonBlank
    severity: NonBlank
    category: NonBlank


class _CaseLabels(Frozen):
    case_id: NonBlank
    targets: tuple[_Target, ...]

    @model_validator(mode="after")
    def _unique_targets(self) -> _CaseLabels:
        repeated = sorted(i for i, n in Counter(t.id for t in self.targets).items() if n > 1)
        if repeated:
            raise ValueError(f"duplicate target ids {repeated}")
        return self


class _ReadTarget(BaseModel):
    kind: str
    statement: str


class _ReadCaseLabels(BaseModel):
    case_id: str
    targets: list[_ReadTarget]


class _ReadLabels(BaseModel):
    cases: list[_ReadCaseLabels]


class _ReadRepository(BaseModel):
    repo: str
    head_sha: str
    base_sha: str


class _ReadInput(BaseModel):
    repository: _ReadRepository


class _ReadCase(BaseModel):
    id: str
    input: _ReadInput


class _HandCase(BaseModel):
    """A hand-built case. Extra keys such as split and group are ignored."""

    repo: str
    pr: int | str
    head_sha: str
    base_sha: str
    targets: list[_ReadTarget]


def _explain(error: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
        for item in error.errors(include_input=False, include_url=False)
    )


def _write_private(path: Path, text: str) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)


class InfraReview:
    def __init__(self, options: dict[str, JsonValue]) -> None:
        try:
            self.options = InfraReviewOptions.model_validate(options)
        except ValidationError as error:
            raise SpecError(f"infra_review export options: {_explain(error)}") from error

    def render_input(self, case: Case) -> str:
        try:
            return render_template(self.options.input_template, case)
        except (KeyError, IndexError, AttributeError) as error:
            raise ValueError(
                f"{case.id}: input_template refers to {error}, which the case does not carry"
            ) from error

    def _row(self, item: Admitted) -> tuple[_CaseLine, _CaseLabels]:
        case = item.case
        findings: list[Finding] = []
        for claim in item.claims:
            if not isinstance(claim, Finding):
                raise ValueError(
                    f"{case.id}: claim {claim.id} is a {claim.kind}; infra_review exports findings only"
                )
            findings.append(claim)
        source = self.options.control_source_label if case.is_control else case.channel
        stamp = case.revision_at.isoformat().replace("+00:00", "Z")
        try:
            line = _CaseLine.model_validate(
                {
                    "id": case.id,
                    "input": {
                        "text": self.render_input(case),
                        "repository": {
                            key: case.pin.get(key, "") for key in ("repo", "head_sha", "base_sha")
                        },
                    },
                    "metadata": {
                        "areas": self.options.areas,
                        "context_tier": self.options.context_tier,
                        "source_labels": [source],
                        "family_id": case.family_id,
                        "revision_at": stamp,
                        "readiness": self.options.readiness,
                    },
                }
            )
            labels = _CaseLabels.model_validate(
                {
                    "case_id": case.id,
                    "targets": [
                        {
                            "id": finding.id,
                            "statement": finding.statement,
                            "evidence_url": finding.evidence_urls[0] if finding.evidence_urls else None,
                            "label_source": case.channel,
                            "severity": finding.severity,
                            "category": finding.category,
                        }
                        for finding in findings
                    ],
                }
            )
        except ValidationError as error:
            raise ValueError(f"{case.id}: {_explain(error)}") from error
        return line, labels

    def write(
        self, admitted: Sequence[Admitted], out_dir: Path, run_info: dict[str, JsonValue]
    ) -> dict[str, Path]:
        if "counts" in run_info:
            raise ValueError("run_info already has a 'counts' key; the manifest writes its own")
        rows = sorted((self._row(item) for item in admitted), key=lambda row: row[0].id)
        repeated = sorted(i for i, n in Counter(line.id for line, _ in rows).items() if n > 1)
        if repeated:
            raise ValueError(f"duplicate case ids {repeated}")
        counts: dict[str, JsonValue] = {
            "cases": len(rows),
            "controls": sum(1 for item in admitted if item.case.is_control),
            "targets": sum(len(labels.targets) for _, labels in rows),
            "families": len({line.metadata.family_id for line, _ in rows}),
        }
        payloads = {
            "cases.jsonl": "".join(
                json.dumps(line.model_dump(mode="json")) + "\n" for line, _ in rows
            ),
            "labels.json": json.dumps(
                {"cases": [labels.model_dump(mode="json", exclude_none=True) for _, labels in rows]},
                indent=2,
            )
            + "\n",
            "manifest.json": json.dumps({**run_info, "counts": counts}, indent=2) + "\n",
        }
        paths = {name: out_dir / name for name in payloads}
        for name, text in payloads.items():
            _write_private(paths[name], text)
        return paths

    def parse_expected(self, path: Path) -> list[Expected]:
        try:
            if path.is_dir():
                return _read_export(path)
            return _read_hand_list(path)
        except ValidationError as error:
            raise ValueError(f"{path}: {_explain(error)}") from error


def _references(targets: list[_ReadTarget]) -> tuple[str, ...]:
    return tuple(target.statement for target in targets if target.kind == "reference")


def _read_export(directory: Path) -> list[Expected]:
    cases = [
        _ReadCase.model_validate_json(line)
        for line in (directory / "cases.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    labels = _ReadLabels.model_validate_json((directory / "labels.json").read_text(encoding="utf-8"))
    statements = {entry.case_id: _references(entry.targets) for entry in labels.cases}
    return [
        Expected(
            episode_id=case.id.removesuffix(f"--{case.input.repository.head_sha}"),
            pin=case.input.repository.model_dump(),
            statements=statements.get(case.id, ()),
        )
        for case in cases
    ]


def _read_hand_list(path: Path) -> list[Expected]:
    hand = TypeAdapter(list[_HandCase]).validate_json(path.read_text(encoding="utf-8"))
    return [
        Expected(
            episode_id=f"{case.repo.replace('/', '--')}--{case.pr}",
            pin={"repo": case.repo, "head_sha": case.head_sha, "base_sha": case.base_sha},
            statements=_references(case.targets),
        )
        for case in hand
    ]
