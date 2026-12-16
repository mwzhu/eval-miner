"""Feeds a written export to the consumer's own `curate` CLI. Needs the consumer checkout."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from evalminer.exporters.infra_review import InfraReview
from tests.exporters.builders import REVIEW_OPTIONS, control_case, finding_case

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_infra_review_export.sh"


@pytest.mark.consumer
def test_consumer_curate_accepts_an_export(tmp_path: Path) -> None:
    checkout = os.environ.get("EVALMINER_CONSUMER")
    if not checkout:
        pytest.skip("EVALMINER_CONSUMER names a checkout of the consumer repository")
    out = tmp_path / "export"
    out.mkdir()
    InfraReview(dict(REVIEW_OPTIONS)).write([finding_case(10), control_case(11)], out, {"spec": "synthetic"})

    result = subprocess.run(
        ["bash", str(SCRIPT), str(out), checkout], capture_output=True, text=True, timeout=900
    )

    assert result.returncode == 0, result.stdout + result.stderr
    manifest = Path(result.stdout.strip().splitlines()[-1].removeprefix("consumer manifest: "))
    counts = json.loads(manifest.read_text())["counts"]
    assert (counts["cases"], counts["targets"], counts["unlabeled_cases"]) == (2, 1, 1)
