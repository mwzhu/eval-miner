"""A plain YAML case list, the shape of our internal YAML eval cases. One file, sorted by case id."""

from __future__ import annotations

import os
from collections import Counter
from pathlib import Path
from typing import Annotated, Literal, Sequence

import yaml
from pydantic import AfterValidator, BaseModel, JsonValue, ValidationError, model_validator

from evalminer.cases import Admitted, Case, Finding, Verdict
from evalminer.exporters import Expected, render_template
from evalminer.spec import SpecError
from evalminer.timeline import Frozen

# A control has no statement to recall, so parse_expected maps this value back to no statements.
NO_FINDINGS = "no findings"


def _non_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    return value


NonBlank = Annotated[str, AfterValidator(_non_blank)]


class CaseYamlOptions(Frozen):
    file: NonBlank = "cases.yaml"
    purpose: NonBlank = "capability"
    input_template: NonBlank

    @model_validator(mode="after")
    def _plain_filename(self) -> CaseYamlOptions:
        if Path(self.file).name != self.file:
            raise ValueError("file must be a bare file name, not a path")
        return self


class _Row(Frozen):
    id: NonBlank
    input: NonBlank
    purpose: NonBlank
    gold: Literal["proposed"] = "proposed"
    expect: NonBlank | tuple[NonBlank, ...]
    evidence: tuple[NonBlank, ...]
    family: NonBlank


class _ReadRow(BaseModel):
    id: str
    expect: str | list[str]


class _Dumper(yaml.SafeDumper):
    pass


def _represent_str(dumper: yaml.SafeDumper, data: str) -> yaml.ScalarNode:
    """Multi-line text reads as a block, so a reviewer can read the case input in the file."""
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|" if "\n" in data else None)


_Dumper.add_representer(str, _represent_str)


def _explain(error: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
        for item in error.errors(include_input=False, include_url=False)
    )


def _write_private(path: Path, text: str) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)


def _expect(item: Admitted) -> str | tuple[str, ...]:
    claims = item.claims
    if not claims:
        return NO_FINDINGS
    verdicts = [claim for claim in claims if isinstance(claim, Verdict)]
    findings = [claim for claim in claims if isinstance(claim, Finding)]
    if verdicts and findings:
        raise ValueError(f"{item.case.id}: a case holds findings or a verdict, not both")
    if verdicts:
        if len(verdicts) > 1:
            raise ValueError(f"{item.case.id}: a case holds one verdict, found {len(verdicts)}")
        return verdicts[0].value
    return tuple(finding.statement for finding in findings)


class CaseYaml:
    def __init__(self, options: dict[str, JsonValue]) -> None:
        try:
            self.options = CaseYamlOptions.model_validate(options)
        except ValidationError as error:
            raise SpecError(f"case_yaml export options: {_explain(error)}") from error

    def render_input(self, case: Case) -> str:
        try:
            return render_template(self.options.input_template, case)
        except (KeyError, IndexError, AttributeError) as error:
            raise ValueError(
                f"{case.id}: input_template refers to {error}, which the case does not carry"
            ) from error

    def _row(self, item: Admitted) -> _Row:
        case = item.case
        urls = dict.fromkeys(url for claim in item.claims for url in claim.evidence_urls)
        try:
            return _Row.model_validate(
                {
                    "id": case.id,
                    "input": self.render_input(case),
                    "purpose": self.options.purpose,
                    "expect": _expect(item),
                    "evidence": list(urls),
                    "family": case.family_id,
                }
            )
        except ValidationError as error:
            raise ValueError(f"{case.id}: {_explain(error)}") from error

    def write(
        self, admitted: Sequence[Admitted], out_dir: Path, run_info: dict[str, JsonValue]
    ) -> dict[str, Path]:
        rows = sorted((self._row(item) for item in admitted), key=lambda row: row.id)
        repeated = sorted(i for i, n in Counter(row.id for row in rows).items() if n > 1)
        if repeated:
            raise ValueError(f"duplicate case ids {repeated}")
        text = yaml.dump(
            [row.model_dump(mode="json") for row in rows],
            Dumper=_Dumper,
            sort_keys=False,
            allow_unicode=True,
            width=1000,
        )
        path = out_dir / self.options.file
        _write_private(path, text)
        return {self.options.file: path}

    def parse_expected(self, path: Path) -> list[Expected]:
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                raise ValueError("expected a YAML list of cases")
            rows = [_ReadRow.model_validate(entry) for entry in raw]
        except (yaml.YAMLError, ValidationError, ValueError) as error:
            detail = _explain(error) if isinstance(error, ValidationError) else str(error)
            raise ValueError(f"{path}: {detail}") from error
        return [
            Expected(
                episode_id=row.id.rsplit("--", 1)[0],
                pin={},
                statements=_statements(row.expect),
            )
            for row in rows
        ]


def _statements(expect: str | list[str]) -> tuple[str, ...]:
    if isinstance(expect, str):
        return () if expect == NO_FINDINGS else (expect,)
    return tuple(expect)
