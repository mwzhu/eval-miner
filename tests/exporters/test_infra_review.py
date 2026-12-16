from __future__ import annotations

import json
import stat
from datetime import datetime
from pathlib import Path

import pytest

from evalminer.cases import Admitted
from evalminer.exporters import Expected, make_exporter
from evalminer.exporters.infra_review import ANSWER_KEYS, InfraReview, _Metadata
from evalminer.spec import SpecError, load_spec
from tests.exporters.builders import (
    BASE_A,
    BASE_B,
    HEAD_A,
    HEAD_B,
    REPO,
    REVIEW_OPTIONS,
    STATEMENT,
    control_case,
    finding_case,
    make_case,
    make_finding,
    make_verdict,
)

SPECS = Path(__file__).resolve().parents[2] / "specs"
RUN_INFO = {"spec": "infra-pr-review", "run": "synthetic"}
STAMP = "2026-10-20T12:30:00Z"


def exporter() -> InfraReview:
    return InfraReview(dict(REVIEW_OPTIONS))


def export(tmp_path: Path, admitted: list[Admitted], name: str = "out") -> dict[str, Path]:
    out = tmp_path / name
    out.mkdir()
    return exporter().write(admitted, out, dict(RUN_INFO))


def three_cases() -> list[Admitted]:
    second = make_finding("bbbbbbbbbbbb", statement="Second\nm\nTrigger: t\nImpact: i\nFeasible correction: c", urls=(), severity="low", category="design_slop")
    return [
        control_case(11, family="INFRA-11"),
        finding_case(12, make_finding("aaaaaaaaaaaa", urls=("https://example.test/a", "https://example.test/b")), second, head=HEAD_B, base=BASE_B, family="INFRA-10"),
        finding_case(10, family="INFRA-10"),
    ]


def case_line(pr: int, head: str, base: str, family: str, label: str) -> dict:
    return {
        "id": f"acme--infra--{pr}--{head}",
        "input": {
            "text": f"Review {REPO} PR #{pr} at {head} on top of {base}, as of {STAMP}.",
            "repository": {"repo": REPO, "head_sha": head, "base_sha": base},
        },
        "metadata": {
            "areas": ["infrastructure"],
            "context_tier": "Unknown",
            "source_labels": [label],
            "family_id": family,
            "revision_at": STAMP,
            "readiness": "Unknown",
        },
    }


def test_write_exact_files(tmp_path: Path) -> None:
    paths = export(tmp_path, three_cases())

    assert sorted(paths) == ["cases.jsonl", "labels.json", "manifest.json"]
    lines = paths["cases.jsonl"].read_text().splitlines()
    assert lines == [
        json.dumps(case_line(10, HEAD_A, BASE_A, "INFRA-10", "review-thread")),
        json.dumps(case_line(11, HEAD_A, BASE_A, "INFRA-11", "approved-without-review-threads")),
        json.dumps(case_line(12, HEAD_B, BASE_B, "INFRA-10", "review-thread")),
    ]
    first_target = {
        "id": "f-0123456789ab",
        "kind": "reference",
        "resolution": "resolved",
        "statement": STATEMENT,
        "evidence_url": "https://example.test/thread/1",
        "label_source": "review-thread",
        "severity": "high",
        "category": "correctness",
    }
    labels = json.loads(paths["labels.json"].read_text())
    assert labels == {
        "cases": [
            {"case_id": f"acme--infra--10--{HEAD_A}", "targets": [first_target]},
            {"case_id": f"acme--infra--11--{HEAD_A}", "targets": []},
            {
                "case_id": f"acme--infra--12--{HEAD_B}",
                "targets": [
                    {**first_target, "id": "f-aaaaaaaaaaaa", "evidence_url": "https://example.test/a"},
                    {
                        "id": "f-bbbbbbbbbbbb",
                        "kind": "reference",
                        "resolution": "resolved",
                        "statement": "Second\nm\nTrigger: t\nImpact: i\nFeasible correction: c",
                        "label_source": "review-thread",
                        "severity": "low",
                        "category": "design_slop",
                    },
                ],
            },
        ]
    }
    assert list(labels["cases"][0]["targets"][0]) == list(first_target)
    assert json.loads(paths["manifest.json"].read_text()) == {
        "spec": "infra-pr-review",
        "run": "synthetic",
        "counts": {"cases": 3, "controls": 1, "targets": 3, "families": 2},
    }


def test_no_answer_text_reaches_cases_file(tmp_path: Path) -> None:
    paths = export(tmp_path, three_cases())

    text = paths["cases.jsonl"].read_text()
    for needle in (STATEMENT.splitlines()[1], "f-0123456789ab", "example.test", "reference"):
        assert needle not in text


def test_files_are_private_and_deterministic(tmp_path: Path) -> None:
    forward = export(tmp_path, three_cases(), "forward")
    backward = export(tmp_path, list(reversed(three_cases())), "backward")

    for name, path in forward.items():
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert path.read_bytes() == backward[name].read_bytes()


def test_case_text_is_render_input(tmp_path: Path) -> None:
    admitted = three_cases()
    paths = export(tmp_path, admitted)

    written = {row["id"]: row["input"]["text"] for row in map(json.loads, paths["cases.jsonl"].read_text().splitlines())}
    assert written == {item.case.id: exporter().render_input(item.case) for item in admitted}


def test_real_spec_options_render_the_documented_input(tmp_path: Path) -> None:
    spec = load_spec(SPECS / "infra-pr-review.yaml")
    real = make_exporter(spec.export)
    case = make_case(10)

    assert real.render_input(case) == (
        f"Review the exact infrastructure change in {REPO} PR #10.\n"
        f"Head: {HEAD_A}\n"
        f"Diff base: {BASE_A}\n"
        f"Revision time: {STAMP}\n"
        "The full diff and tracked repository are supplied by the pinned repository tools. No saved Terraform plan is supplied."
    )
    out = tmp_path / "real"
    out.mkdir()
    real.write([finding_case(10)], out, {})
    assert json.loads((out / "cases.jsonl").read_text())["metadata"]["source_labels"] == ["review-thread"]


def test_non_utc_offset_is_kept(tmp_path: Path) -> None:
    at = datetime.fromisoformat("2026-10-20T08:30:00-04:00")
    paths = export(tmp_path, [finding_case(10, at=at)])

    assert json.loads(paths["cases.jsonl"].read_text())["metadata"]["revision_at"] == "2026-10-20T08:30:00-04:00"


BAD_CASES = {
    "duplicate case ids": ([finding_case(10), finding_case(10)], "duplicate case ids"),
    "duplicate target ids": (
        [finding_case(10, make_finding("aaaaaaaaaaaa"), make_finding("aaaaaaaaaaaa"))],
        "duplicate target ids",
    ),
    "uppercase head sha": ([finding_case(10, head="A1" * 20)], "head_sha: .*40 lowercase hex"),
    "short base sha": ([finding_case(10, base="b2" * 19)], "base_sha: .*40 lowercase hex"),
    "head sha with trailing newline": ([finding_case(10, head="a1" * 20 + "\n")], "head_sha: .*40 lowercase hex"),
    "naive revision time": ([finding_case(10, at=datetime(2026, 10, 20, 12, 30))], "revision_at: .*timezone"),
    "blank family": ([finding_case(10, family=" ")], "family_id: .*blank"),
    "blank channel": ([finding_case(10, channel=" ")], "source_labels.0: .*blank"),
    "blank statement": ([finding_case(10, make_finding(statement=" "))], "targets.0.statement: .*blank"),
    "blank severity": ([finding_case(10, make_finding(severity=""))], "targets.0.severity: .*blank"),
    "verdict claim": ([Admitted(case=make_case(10), claims=(make_verdict(),))], "verdict; infra_review exports findings only"),
    "template needs an attr the case lacks": (
        [Admitted(case=make_case(10).model_copy(update={"attrs": {}}), claims=(make_finding(),))],
        "input_template refers to 'number'",
    ),
}


@pytest.mark.parametrize(("admitted", "message"), BAD_CASES.values(), ids=BAD_CASES.keys())
def test_refuses_before_writing(tmp_path: Path, admitted: list[Admitted], message: str) -> None:
    out = tmp_path / "out"
    out.mkdir()

    with pytest.raises(ValueError, match=message):
        exporter().write(admitted, out, dict(RUN_INFO))

    assert list(out.iterdir()) == []


def test_refusal_names_the_case_and_not_the_value(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    bad = finding_case(10, make_finding(statement="secret mined text"), head="A1" * 20)

    with pytest.raises(ValueError) as caught:
        exporter().write([bad], out, dict(RUN_INFO))

    assert "acme--infra--10--" in str(caught.value)
    assert "secret mined text" not in str(caught.value)


@pytest.mark.parametrize(
    ("pin", "message"),
    [
        ({"head_sha": HEAD_A, "base_sha": BASE_A}, "input.repository.repo: .*blank"),
        ({"repo": REPO, "head_sha": HEAD_A}, "input.repository.base_sha: .*40 lowercase hex"),
    ],
    ids=["no repo", "no base sha"],
)
def test_pin_must_be_complete(tmp_path: Path, pin: dict[str, str], message: str) -> None:
    out = tmp_path / "out"
    out.mkdir()
    pin_free = InfraReview({**REVIEW_OPTIONS, "input_template": "Review PR #{attrs[number]}"})
    bad = Admitted(case=make_case(10).model_copy(update={"pin": pin}), claims=(make_finding(),))

    with pytest.raises(ValueError, match=message):
        pin_free.write([bad], out, dict(RUN_INFO))


def test_run_info_cannot_claim_the_counts_key(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()

    with pytest.raises(ValueError, match="counts"):
        exporter().write([finding_case(10)], out, {"counts": {}})


@pytest.mark.parametrize("key", sorted(ANSWER_KEYS))
def test_metadata_cannot_hold_a_grader_field(key: str) -> None:
    """write() has no route to such a key, so the guard is checked on the model that shapes metadata."""
    metadata = {
        "areas": ["infrastructure"],
        "context_tier": "Unknown",
        "source_labels": ["review-thread"],
        "family_id": "INFRA-10",
        "revision_at": STAMP,
        "readiness": "Unknown",
    }
    _Metadata.model_validate(metadata)

    with pytest.raises(ValueError, match="belong in labels.json"):
        _Metadata.model_validate({**metadata, key: []})


@pytest.mark.parametrize(
    "options",
    [
        {**REVIEW_OPTIONS, "extra_key": "x"},
        {**REVIEW_OPTIONS, "areas": []},
        {**REVIEW_OPTIONS, "areas": [" "]},
        {**REVIEW_OPTIONS, "context_tier": ""},
        {**REVIEW_OPTIONS, "control_source_label": " "},
        {k: v for k, v in REVIEW_OPTIONS.items() if k != "readiness"},
    ],
    ids=["unknown key", "no areas", "blank area", "blank tier", "blank control label", "missing readiness"],
)
def test_bad_options_are_a_spec_error(options: dict) -> None:
    with pytest.raises(SpecError, match="infra_review export options"):
        InfraReview(options)


def test_parse_expected_reads_a_written_export(tmp_path: Path) -> None:
    paths = export(tmp_path, three_cases())

    expected = exporter().parse_expected(paths["cases.jsonl"].parent)

    second = "Second\nm\nTrigger: t\nImpact: i\nFeasible correction: c"
    assert expected == [
        Expected(episode_id="acme--infra--10", pin={"repo": REPO, "head_sha": HEAD_A, "base_sha": BASE_A}, statements=(STATEMENT,)),
        Expected(episode_id="acme--infra--11", pin={"repo": REPO, "head_sha": HEAD_A, "base_sha": BASE_A}, statements=()),
        Expected(episode_id="acme--infra--12", pin={"repo": REPO, "head_sha": HEAD_B, "base_sha": BASE_B}, statements=(STATEMENT, second)),
    ]


def test_parse_expected_keeps_a_case_id_that_has_no_head_suffix(tmp_path: Path) -> None:
    out = tmp_path / "hand"
    out.mkdir()
    line = {"id": "hand-built-1", "input": {"text": "t", "repository": {"repo": REPO, "head_sha": HEAD_A, "base_sha": BASE_A}}, "metadata": {"note": "extra keys are fine"}}
    (out / "cases.jsonl").write_text(json.dumps(line) + "\n")
    (out / "labels.json").write_text(json.dumps({"cases": [{"case_id": "hand-built-1", "targets": [{"id": "t1", "kind": "new_valid", "statement": "ignored"}, {"id": "t2", "kind": "reference", "statement": "kept"}]}]}))

    assert exporter().parse_expected(out) == [
        Expected(episode_id="hand-built-1", pin={"repo": REPO, "head_sha": HEAD_A, "base_sha": BASE_A}, statements=("kept",))
    ]


def test_parse_expected_reads_a_hand_built_list(tmp_path: Path) -> None:
    path = tmp_path / "expected.json"
    path.write_text(
        json.dumps(
            [
                {
                    "repo": "acme/infra",
                    "pr": 7,
                    "head_sha": HEAD_A,
                    "base_sha": BASE_A,
                    "status": "known_bug",
                    "split": "dev",
                    "group": ["x"],
                    "targets": [
                        {"id": "t1", "kind": "reference", "resolution": "resolved", "statement": "first"},
                        {"id": "t2", "kind": "new_valid", "resolution": "unresolved", "statement": "skipped"},
                        {"id": "t3", "kind": "reference", "resolution": "unresolved", "statement": "second"},
                    ],
                },
                {"repo": "acme/other", "pr": "8", "head_sha": HEAD_B, "base_sha": BASE_B, "status": "reviewed_clean", "targets": []},
            ]
        )
    )

    assert exporter().parse_expected(path) == [
        Expected(episode_id="acme--infra--7", pin={"repo": "acme/infra", "head_sha": HEAD_A, "base_sha": BASE_A}, statements=("first", "second")),
        Expected(episode_id="acme--other--8", pin={"repo": "acme/other", "head_sha": HEAD_B, "base_sha": BASE_B}, statements=()),
    ]


def test_parse_expected_rejects_a_malformed_hand_list(tmp_path: Path) -> None:
    path = tmp_path / "expected.json"
    path.write_text(json.dumps({"repo": "acme/infra"}))

    with pytest.raises(ValueError, match=str(path)):
        exporter().parse_expected(path)
