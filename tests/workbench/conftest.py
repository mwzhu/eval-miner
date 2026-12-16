"""Synthetic finished runs for workbench tests. Built once per session, copied per test."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.workbench.synth import build_findings_run, build_verdict_run


@pytest.fixture(scope="session")
def _synthetic(tmp_path_factory) -> dict[str, Path]:
    root = tmp_path_factory.mktemp("synthetic")
    return {"findings": build_findings_run(root / "findings"), "verdict": build_verdict_run(root / "verdict")}


def _copy(built: Path, tmp_path: Path, name: str) -> Path:
    """The run dir and its sibling cache and episodes file move together, so the spec's source path must be rewritten."""
    target = tmp_path / name
    shutil.copytree(built.parent, target)
    lock = target / "run" / "spec.lock.yaml"
    lock.write_text(lock.read_text().replace(str(built.parent), str(target)))
    return target / "run"


@pytest.fixture
def findings_run(_synthetic, tmp_path) -> Path:
    """A finished findings-shaped run dir: 19 admitted cases, 4 controls, 26 findings, dropped drafts."""
    return _copy(_synthetic["findings"], tmp_path, "findings")


@pytest.fixture
def verdict_run(_synthetic, tmp_path) -> Path:
    """A finished verdict-shaped run dir: 27 admitted cases with one verdict each."""
    return _copy(_synthetic["verdict"], tmp_path, "verdict")


@pytest.fixture
def run_cache(findings_run) -> Path:
    """The cache dir that belongs to `findings_run`."""
    return findings_run.parent / "cache"
