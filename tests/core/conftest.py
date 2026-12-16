import pytest

from evalminer.exporters import EXPORTERS
from tests.core.helpers import STUB


@pytest.fixture(autouse=True)
def stub_exporter(monkeypatch):
    monkeypatch.setitem(EXPORTERS, "stub", STUB)
