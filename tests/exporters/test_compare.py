from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from evalminer.cases import LedgerRow
from evalminer.compare import CompareReport, Missing, Pair, compare, render
from evalminer.exporters.infra_review import InfraReview
from tests.exporters.builders import (
    BASE_A,
    BASE_B,
    HEAD_A,
    HEAD_B,
    HEAD_C,
    REPO,
    REVIEW_OPTIONS,
    finding_case,
    make_finding,
    make_verdict,
)

SPECS = Path(__file__).resolve().parents[2] / "specs"

QUEUE = (
    "Queue retention is too short\n"
    "The queue keeps messages for only 30 seconds.\n"
    "Trigger: a consumer is offline for one minute.\n"
    "Impact: messages are dropped before they are read.\n"
    "Feasible correction: set retention to 3600 seconds."
)
STORAGE = (
    "Storage account allows public blob access\n"
    "The container ACL is set to public read.\n"
    "Trigger: any anonymous client requests a blob.\n"
    "Impact: private data is exposed.\n"
    "Feasible correction: set the container access level to private."
)
LONG = "A statement that no mined claim comes near, written long enough to be cut at eighty characters in the report"


def pin(head: str, base: str) -> dict[str, str]:
    return {"repo": REPO, "head_sha": head, "base_sha": base}


def run_dir(tmp_path: Path, spec: str, rows: list[LedgerRow]) -> Path:
    run = tmp_path / "run"
    run.mkdir()
    shutil.copy(SPECS / spec, run / "spec.lock.yaml")
    (run / "ledger.jsonl").write_text("".join(row.model_dump_json() + "\n" for row in rows))
    return run


def hand_case(pr: int, head: str, base: str, statements: list[str], status: str = "known_bug") -> dict:
    targets = [{"id": f"t{i}", "kind": "reference", "resolution": "resolved", "statement": s} for i, s in enumerate(statements)]
    return {"repo": REPO, "pr": pr, "head_sha": head, "base_sha": base, "status": status, "targets": targets}


@pytest.fixture
def review_report(tmp_path: Path) -> CompareReport:
    rows = [
        LedgerRow(episode_id="acme--infra--10", status="admitted", case_id="c10", state_id=HEAD_A, pin=pin(HEAD_A, BASE_A), claims=(make_finding(statement=QUEUE),)),
        LedgerRow(episode_id="acme--infra--11", status="admitted", case_id="c11", state_id=HEAD_C, pin=pin(HEAD_C, BASE_B), claims=(make_finding("bbbbbbbbbbbb", statement=STORAGE),)),
        LedgerRow(episode_id="acme--infra--12", status="rejected", reason="no later change could have fixed it"),
        LedgerRow(episode_id="acme--infra--14", status="control", case_id="c14", state_id=HEAD_A, pin=pin(HEAD_A, BASE_A)),
        LedgerRow(episode_id="acme--infra--97", status="skipped", reason="no drafts"),
        LedgerRow(episode_id="acme--infra--98", status="control", case_id="c98", pin=pin(HEAD_A, BASE_A)),
        LedgerRow(episode_id="acme--infra--99", status="admitted", case_id="c99", pin=pin(HEAD_A, BASE_A), claims=(make_finding("cccccccccccc", statement=QUEUE),)),
    ]
    expected = [
        hand_case(10, HEAD_A, BASE_A, ["The queue keeps messages for only 30 seconds, so a slow consumer loses them.", "Wildcard principals grant public access."]),
        hand_case(11, HEAD_B, BASE_B, ["Container ACL allows anonymous public read of blobs, which exposes private data."]),
        hand_case(12, HEAD_A, BASE_A, [LONG]),
        hand_case(13, HEAD_A, BASE_A, ["Never discovered by the run."]),
        hand_case(14, HEAD_A, BASE_A, [], status="reviewed_clean"),
    ]
    expected[0]["targets"].append({"id": "tx", "kind": "new_valid", "resolution": "unresolved", "statement": "Not a reference, so not counted."})
    path = tmp_path / "expected.json"
    path.write_text(json.dumps(expected))
    return compare(run_dir(tmp_path, "infra-pr-review.yaml", rows), path)


def test_review_run_against_a_hand_built_list(review_report: CompareReport) -> None:
    report = review_report

    assert report.expected_total == 5
    assert report.recalled == 3
    assert report.episode_recall == pytest.approx(0.6)
    assert report.pin_matched == 2
    assert report.pin_match == pytest.approx(2 / 3)
    assert report.statements_total == 5
    assert report.statements_matched == 2
    assert report.statement_recall == pytest.approx(0.4)
    assert report.extra == 1


def test_missing_episodes_carry_the_ledger_reason(review_report: CompareReport) -> None:
    assert review_report.missing == (
        Missing(episode_id="acme--infra--12", status="rejected", reason="no later change could have fixed it"),
        Missing(episode_id="acme--infra--13", status="not discovered"),
    )


def test_pairs_keep_the_best_title_and_score(review_report: CompareReport) -> None:
    pairs = review_report.pairs

    assert [(p.expected, p.mined) for p in pairs] == [
        ("The queue keeps messages for only 30 seconds, so a slow consumer loses them.", "Queue retention is too short"),
        ("Wildcard principals grant public access.", ""),
        ("Container ACL allows anonymous public read of blobs, which exposes private data.", "Storage account allows public blob access"),
        (LONG[:80], ""),
        ("Never discovered by the run.", ""),
    ]
    assert [p.score for p in pairs] == pytest.approx([10 / 33, 0.0, 8 / 30, 0.0, 0.0])
    assert len(pairs[3].expected) == 80


def test_render_is_a_short_markdown_report(review_report: CompareReport) -> None:
    assert render(review_report) == (
        "# Compare report\n"
        "\n"
        "- Episode recall: 3 of 5 (60.0%)\n"
        "- Pin match: 2 of 3 recalled (66.7%)\n"
        "- Statement recall: 2 of 5 (40.0%), matched at token overlap 0.2."
        " Word overlap misses paraphrases and can pair unrelated findings. Read the pairs below."
        " A statement is paired with the round on the expected pin when there is one.\n"
        "- Extra admitted rows with no expected episode: 1\n"
        "\n"
        "## Missing episodes\n"
        "\n"
        "- `acme--infra--12`: rejected: no later change could have fixed it\n"
        "- `acme--infra--13`: not discovered\n"
        "\n"
        "## Statement pairs\n"
        "\n"
        "| Expected | Best mined | Score |\n"
        "|---|---|---|\n"
        "| The queue keeps messages for only 30 seconds, so a slow consumer loses them. | Queue retention is too short | 0.30 |\n"
        "| Wildcard principals grant public access. | - | 0.00 |\n"
        "| Container ACL allows anonymous public read of blobs, which exposes private data. | Storage account allows public blob access | 0.27 |\n"
        f"| {LONG[:80]} | - | 0.00 |\n"
        "| Never discovered by the run. | - | 0.00 |\n"
    )


def test_a_directory_export_is_a_valid_expected_set(tmp_path: Path) -> None:
    mined = tmp_path / "mined"
    mined.mkdir()
    InfraReview(dict(REVIEW_OPTIONS)).write([finding_case(10, make_finding(statement=QUEUE))], mined, {})
    rows = [LedgerRow(episode_id="acme--infra--10", status="admitted", case_id="c10", pin=pin(HEAD_A, BASE_A), claims=(make_finding(statement=QUEUE),))]

    report = compare(run_dir(tmp_path, "infra-pr-review.yaml", rows), mined)

    assert (report.expected_total, report.recalled, report.pin_matched, report.statements_matched) == (1, 1, 1, 1)
    assert report.pairs == (Pair(expected=QUEUE[:80], mined="Queue retention is too short", score=1.0),)


def test_verdict_run_against_a_case_yaml_set(tmp_path: Path) -> None:
    expected = tmp_path / "expected.yaml"
    expected.write_text(
        f"- id: acme--infra--10--{HEAD_A}\n  expect: approve\n"
        f"- id: acme--infra--11--{HEAD_B}\n  expect: request_changes\n"
        f"- id: acme--infra--12--{HEAD_C}\n  expect: approve\n"
    )
    rows = [
        LedgerRow(episode_id="acme--infra--10", status="admitted", case_id="c10", pin=pin(HEAD_A, BASE_A), claims=(make_verdict("approve"),)),
        LedgerRow(episode_id="acme--infra--11", status="admitted", case_id="c11", pin=pin(HEAD_B, BASE_B), claims=(make_verdict("approve"),)),
    ]

    report = compare(run_dir(tmp_path, "infra-pr-approval.yaml", rows), expected)

    assert report.expected_total == 3
    assert report.recalled == 2
    assert report.pin_matched == 2
    assert report.pin_match == 1.0
    assert report.statements_total == 3
    assert report.statements_matched == 1
    assert report.statement_recall == pytest.approx(1 / 3)
    assert report.extra == 0
    assert report.pairs == (
        Pair(expected="approve", mined="approve", score=1.0),
        Pair(expected="request_changes", mined="", score=0.0),
        Pair(expected="approve", mined="", score=0.0),
    )
    assert report.missing == (Missing(episode_id="acme--infra--12", status="not discovered"),)


def test_an_episode_with_one_matching_row_among_several_counts(tmp_path: Path) -> None:
    rows = [
        LedgerRow(episode_id="acme--infra--10", status="rejected", reason="gate"),
        LedgerRow(episode_id="acme--infra--10", status="admitted", case_id="c10", pin=pin(HEAD_B, BASE_B), claims=(make_finding(statement=QUEUE),)),
        LedgerRow(episode_id="acme--infra--10", status="admitted", case_id="c10b", pin=pin(HEAD_A, BASE_A), claims=(make_finding("bbbbbbbbbbbb", statement=STORAGE),)),
    ]
    path = tmp_path / "expected.json"
    path.write_text(json.dumps([hand_case(10, HEAD_A, BASE_A, ["Container ACL allows anonymous public read of blobs."])]))

    report = compare(run_dir(tmp_path, "infra-pr-review.yaml", rows), path)

    assert (report.recalled, report.pin_matched, report.statements_matched, report.extra, report.missing) == (1, 1, 1, 0, ())
    assert report.pairs[0].mined == "Storage account allows public blob access"


def test_nothing_expected_gives_zero_ratios(tmp_path: Path) -> None:
    path = tmp_path / "expected.json"
    path.write_text("[]")

    report = compare(run_dir(tmp_path, "infra-pr-review.yaml", []), path)

    assert (report.expected_total, report.episode_recall, report.pin_match, report.statement_recall) == (0, 0.0, 0.0, 0.0)


def test_a_bad_ledger_line_is_named(tmp_path: Path) -> None:
    run = run_dir(tmp_path, "infra-pr-review.yaml", [])
    (run / "ledger.jsonl").write_text('{"episode_id": "x", "status": "admitted"}\n{"episode_id": "y", "status": "nonsense"}\n')
    path = tmp_path / "expected.json"
    path.write_text("[]")

    with pytest.raises(ValueError, match=r"ledger.jsonl:2: .*status"):
        compare(run, path)


def test_a_statement_is_paired_only_with_the_round_on_the_expected_pin(tmp_path: Path) -> None:
    rows = [
        LedgerRow(episode_id="acme--infra--20", status="admitted", case_id="c20a", state_id=HEAD_A, pin=pin(HEAD_A, BASE_A), claims=(make_finding(statement=QUEUE),)),
        LedgerRow(episode_id="acme--infra--20", status="admitted", case_id="c20b", state_id=HEAD_B, pin=pin(HEAD_B, BASE_A), claims=(make_finding("bbbbbbbbbbbb", statement=STORAGE),)),
    ]
    path = tmp_path / "expected.json"
    path.write_text(json.dumps([hand_case(20, HEAD_A, BASE_A, [QUEUE, "Container ACL allows anonymous public read of blobs, which exposes private data."])]))

    report = compare(run_dir(tmp_path, "infra-pr-review.yaml", rows), path)

    assert (report.recalled, report.pin_matched) == (1, 1)
    assert [(p.mined, p.score >= 0.2) for p in report.pairs] == [
        ("Queue retention is too short", True),
        ("Queue retention is too short", False),
    ]
    assert report.statements_matched == 1

