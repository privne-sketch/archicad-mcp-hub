import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_archicad import CALLS, FakeArchicad  # noqa: E402


@pytest.fixture
def archicad():
    fake = FakeArchicad().start()
    yield fake
    fake.stop()


@pytest.fixture
def calls():
    return CALLS


@pytest.fixture(autouse=True)
def clean_journal(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_JOURNAL", str(tmp_path / "journal.jsonl"))
    monkeypatch.setenv("ARCHICAD_MCP_MODE", "confirm-writes")
    monkeypatch.setenv("ARCHICAD_MCP_JOURNAL_DISABLE", "")
    yield
