from __future__ import annotations

import stat
from pathlib import Path

import pytest
import yaml

from evalminer.cases import Admitted
from evalminer.exporters import Expected, make_exporter
from evalminer.exporters.case_yaml import CaseYaml
from evalminer.spec import SpecError, load_spec
from tests.exporters.builders import (
    BASE_A,
    HEAD_A,
    HEAD_B,
    REPO,
    STATEMENT,
    TEMPLATE,
    control_case,
    finding_case,
    make_case,
    make_finding,
    make_verdict,
)

SPECS = Path(__file__).resolve().parents[2] / "specs"
STAMP = "2026-10-20T12:30:00Z"


def exporter(**options: str) -> CaseYaml:
    return CaseYaml({"input_template": TEMPLATE, **options})


def rendered(pr: int, head: str = HEAD_A, base: str = BASE_A) -> str:
    return f"Review {REPO} PR #{pr} at {head} on top of {base}, as of {STAMP}."


def export(tmp_path: Path, admitted: list[Admitted], **options: str) -> list[dict]:
    out = tmp_path / "out"
    out.mkdir()
    paths = exporter(**options).write(admitted, out, {})
    assert list(paths) == [options.get("file", "cases.yaml")]
    return yaml.safe_load(next(iter(paths.values())).read_text())


def test_verdict_claim(tmp_path: Path) -> None:
    verdict = make_verdict("request_changes", urls=("https://example.test/review/9",))

    rows = export(tmp_path, [Admitted(case=make_case(10), claims=(verdict,))])

    assert rows == [
        {
            "id": f"acme--infra--10--{HEAD_A}",
            "input": rendered(10),
            "purpose": "capability",
            "gold": "proposed",
            "expect": "request_changes",
            "evidence": ["https://example.test/review/9"],
            "family": "INFRA-10",
        }
    ]
    assert list(rows[0]) == ["id", "input", "purpose", "gold", "expect", "evidence", "family"]


def test_finding_claims_expect_a_list_of_statements_with_unique_evidence(tmp_path: Path) -> None:
    second = make_finding("bbbbbbbbbbbb", statement="Second\nm\nTrigger: t\nImpact: i\nFeasible correction: c", urls=("https://example.test/thread/1", "https://example.test/thread/2"))

    rows = export(tmp_path, [finding_case(10, make_finding(), second)])

    assert rows[0]["expect"] == [STATEMENT, "Second\nm\nTrigger: t\nImpact: i\nFeasible correction: c"]
    assert rows[0]["evidence"] == ["https://example.test/thread/1", "https://example.test/thread/2"]


def test_control_expects_no_findings_and_cases_are_sorted(tmp_path: Path) -> None:
    rows = export(tmp_path, [control_case(11), finding_case(10)])

    assert [row["id"] for row in rows] == [f"acme--infra--10--{HEAD_A}", f"acme--infra--11--{HEAD_A}"]
    assert rows[1]["expect"] == "no findings"
    assert rows[1]["evidence"] == []


def test_input_text_is_render_input(tmp_path: Path) -> None:
    admitted = [finding_case(10), control_case(11), finding_case(12, head=HEAD_B)]

    rows = export(tmp_path, admitted)

    assert {row["id"]: row["input"] for row in rows} == {
        item.case.id: exporter().render_input(item.case) for item in admitted
    }


def test_awkward_text_survives_the_file(tmp_path: Path) -> None:
    template = "line one  \n\tindented\n   leading\n\nunicode é “quoted”: yes\nPR {attrs[number]}\n"
    items = [finding_case(10, make_finding(statement="no\nyes: null\n  - dash\ntrailing  "))]

    rows = export(tmp_path, items, input_template=template)

    assert rows[0]["input"] == template.replace("{attrs[number]}", "10")
    assert rows[0]["expect"] == ["no\nyes: null\n  - dash\ntrailing  "]


def test_file_and_purpose_are_options(tmp_path: Path) -> None:
    rows = export(tmp_path, [finding_case(10)], file="mined.yaml", purpose="regression")

    assert rows[0]["purpose"] == "regression"


def test_file_is_private(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (path,) = exporter().write([finding_case(10)], out, {}).values()

    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    "options",
    [
        {"input_template": TEMPLATE, "extra": 1},
        {"input_template": TEMPLATE, "file": "nested/cases.yaml"},
        {"input_template": TEMPLATE, "file": ""},
        {"input_template": " "},
        {},
    ],
    ids=["unknown key", "path", "blank file", "blank template", "no template"],
)
def test_bad_options_are_a_spec_error(options: dict) -> None:
    with pytest.raises(SpecError, match="case_yaml export options"):
        CaseYaml(options)


@pytest.mark.parametrize(
    ("admitted", "message"),
    [
        ([finding_case(10), finding_case(10)], "duplicate case ids"),
        ([Admitted(case=make_case(10), claims=(make_verdict(), make_verdict("request_changes")))], "one verdict"),
        ([Admitted(case=make_case(10), claims=(make_verdict(), make_finding()))], "findings or a verdict, not both"),
        ([Admitted(case=make_case(10).model_copy(update={"attrs": {}}), claims=(make_verdict(),))], "input_template refers to 'number'"),
        ([Admitted(case=make_case(10, family=" "), claims=(make_verdict(),))], "family: .*blank"),
    ],
    ids=["duplicate ids", "two verdicts", "mixed claims", "missing attr", "blank family"],
)
def test_refuses_before_writing(tmp_path: Path, admitted: list[Admitted], message: str) -> None:
    out = tmp_path / "out"
    out.mkdir()

    with pytest.raises(ValueError, match=message):
        exporter().write(admitted, out, {})

    assert list(out.iterdir()) == []


def test_parse_expected_reads_a_written_file(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    verdict = Admitted(case=make_case(12, head=HEAD_B), claims=(make_verdict("approve"),))
    (path,) = exporter().write([control_case(11), finding_case(10), verdict], out, {}).values()

    assert exporter().parse_expected(path) == [
        Expected(episode_id="acme--infra--10", pin={}, statements=(STATEMENT,)),
        Expected(episode_id="acme--infra--11", pin={}, statements=()),
        Expected(episode_id="acme--infra--12", pin={}, statements=("approve",)),
    ]


def test_parse_expected_rejects_a_file_that_is_not_a_list(tmp_path: Path) -> None:
    path = tmp_path / "cases.yaml"
    path.write_text("id: x\nexpect: y\n")

    with pytest.raises(ValueError, match="expected a YAML list"):
        exporter().parse_expected(path)


def test_real_approval_spec_builds_and_renders() -> None:
    spec = load_spec(SPECS / "infra-pr-approval.yaml")
    real = make_exporter(spec.export)

    assert real.render_input(make_case(10)) == (
        "Decide whether to approve this infrastructure change or request changes.\n"
        f"Repository: {REPO} PR #10\n"
        f"Head: {HEAD_A}\n"
        f"Diff base: {BASE_A}\n"
        f"Revision time: {STAMP}"
    )
