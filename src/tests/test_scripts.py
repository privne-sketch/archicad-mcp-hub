"""Tapir scripts: the index, search in either language, reading, running, installing.

Nothing here touches the network or a real Archicad: downloads go through a fake
``ensure_local`` and execution through a fake runner that records the command line.
"""

from __future__ import annotations

import asyncio
import json
import subprocess

import pytest

from archicad_mcp_hub import scripts as sm
from archicad_mcp_hub import server

SCRIPT = """# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
# /// tapir
# category = "quality-assurance"
# changes = "model"
# min-tapir-version = "1.8.0"
# archicad-versions = [25, 26, 27, 28, 29, 30]
# ///
\"\"\"Numbers doors.\"\"\"
print("done")
"""


@pytest.fixture
def fake_script(tmp_path, monkeypatch):
    """Make every script resolve to one local file with a known header."""
    path = tmp_path / "fake.py"
    path.write_text(SCRIPT, encoding="utf-8")

    def fake_ensure(script):
        return path

    monkeypatch.setattr(sm, "ensure_local", fake_ensure)
    return path


# --------------------------------------------------------------------------- #
# Index
# --------------------------------------------------------------------------- #


def test_index_is_loaded_and_unique():
    counts = sm.counts()
    assert counts["total"] == counts["builtin"] + counts["marketplace"] + counts["community"]
    assert counts["builtin"] >= 8
    assert counts["marketplace"] >= 50
    assert counts["community"] >= 30
    ids = [script.id for script in sm._load()]
    assert len(ids) == len(set(ids))


def test_find_in_english_and_russian():
    english = [script["id"] for script in sm.find("door zone numbering", limit=3)]
    russian = [script["id"] for script in sm.find("двери зоны нумерация", limit=3)]
    assert any("door-window-numbering" in script for script in english)
    assert any("door-window-numbering" in script for script in russian)


def test_find_filters_by_source_and_survives_a_miss():
    assert all(script["source"] == "marketplace"
               for script in sm.find("wall", source="marketplace"))
    assert sm.find("zzzz-qqqq") == []


def test_get_by_id_and_by_name():
    by_id = sm.get("marketplace:zone-area-check")
    assert by_id.name == "Zone Area Check"
    assert sm.get(by_id.name).id == by_id.id
    with pytest.raises(sm.ScriptError):
        sm.get("no-such-script")


def test_risk_follows_the_declared_change():
    assert sm.get("marketplace:zone-area-check").risk == "write"   # unknown -> write
    readonly = next(s for s in sm._load() if s.changes == "read-only")
    assert readonly.risk == "read"


# --------------------------------------------------------------------------- #
# Reading, running, installing
# --------------------------------------------------------------------------- #


def test_read_returns_code_and_parses_the_header(fake_script):
    result = sm.read("marketplace:zone-area-check")
    assert result["changes"] == "model"          # taken from the file, not the index
    assert result["risk"] == "write"
    assert "Numbers doors." in result["code"]
    assert result["path"].endswith("fake.py")


def test_run_builds_the_palette_command(monkeypatch, fake_script):
    seen = {}

    def runner(argv, timeout, env=None):
        seen["argv"], seen["timeout"] = list(argv), timeout
        return subprocess.CompletedProcess(argv, 0, stdout="done\n", stderr="")

    result = sm.run("marketplace:zone-area-check", args=["--csv", "out.csv"], port=19724,
                    timeout=42, runner=runner)
    assert result["ok"] is True and result["exitCode"] == 0
    assert result["stdout"] == "done\n"
    assert seen["timeout"] == 42
    assert seen["argv"][:4] == ["uv", "run", "--script", str(fake_script)]
    assert seen["argv"][4:] == ["--port", "19724", "--csv", "out.csv"]


def test_runner_command_can_be_overridden(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHICAD_MCP_SCRIPT_RUNNER", "/usr/bin/python3")
    assert sm.runner_command(tmp_path / "s.py", 19723) == [
        "/usr/bin/python3", str(tmp_path / "s.py"), "--port", "19723"]


def test_run_reports_a_failing_script(monkeypatch, fake_script):
    def runner(argv, timeout, env=None):
        return subprocess.CompletedProcess(argv, 3, stdout="", stderr="boom")

    result = sm.run("marketplace:zone-area-check", runner=runner)
    assert result["ok"] is False and result["exitCode"] == 3 and "boom" in result["stderr"]


def test_install_copies_the_script_into_custom_scripts(monkeypatch, fake_script, tmp_path):
    destination = tmp_path / "custom-scripts"
    result = sm.install("marketplace:zone-area-check", destination=destination)
    target = destination / sm.get("marketplace:zone-area-check").file
    assert target.read_text(encoding="utf-8") == SCRIPT
    assert result["path"] == str(target)
    assert "Reload scripts" in result["note"]


def test_a_missing_runner_is_explained(monkeypatch, fake_script):
    def runner(argv, timeout, env=None):
        raise FileNotFoundError("uv")

    monkeypatch.setattr(sm, "default_runner", runner)
    with pytest.raises(sm.ScriptError, match="uv"):
        sm.run("marketplace:zone-area-check")


# --------------------------------------------------------------------------- #
# The MCP tools
# --------------------------------------------------------------------------- #


class FakeClient:
    port = 19723


def test_search_tool_returns_the_index(monkeypatch):
    result = server.archicad_scripts_search(query="wall clearance")
    assert result["counts"]["total"] >= 90
    assert result["scripts"][0]["id"] == "marketplace:wall-clearance"
    with pytest.raises(Exception, match="Unknown source"):
        server.archicad_scripts_search(source="nope")


def test_run_tool_asks_before_a_model_change(monkeypatch, fake_script):
    monkeypatch.setattr(server, "_client", lambda port=0: FakeClient())
    monkeypatch.setattr(server, "_policy", None)
    with pytest.raises(Exception, match="confirm=true"):
        server.archicad_script_run("marketplace:zone-area-check")


def test_run_tool_runs_with_confirmation(monkeypatch, fake_script):
    monkeypatch.setattr(server, "_client", lambda port=0: FakeClient())
    monkeypatch.setattr(server, "_policy", None)

    def runner(argv, timeout, env=None):
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    monkeypatch.setattr(sm, "default_runner", runner)
    result = server.archicad_script_run("marketplace:zone-area-check", confirm=True)
    assert result["ok"] and result["mode"] == "confirm-writes"


def test_read_only_script_runs_without_asking(monkeypatch):
    monkeypatch.setattr(server, "_client", lambda port=0: FakeClient())
    monkeypatch.setattr(server, "_policy", None)
    readonly = next(s for s in sm._load() if s.changes == "read-only")
    monkeypatch.setattr(sm, "ensure_local", lambda script: fake_script_path(readonly))

    def runner(argv, timeout, env=None):
        return subprocess.CompletedProcess(argv, 0, stdout="read", stderr="")

    monkeypatch.setattr(sm, "default_runner", runner)
    assert server.archicad_script_run(readonly.id)["ok"] is True


def fake_script_path(script, tmp=None):
    from pathlib import Path

    path = Path("/tmp/_archicad_mcp_readonly.py")
    path.write_text(SCRIPT.replace('changes = "model"', 'changes = "read-only"'),
                    encoding="utf-8")
    return path


def test_install_tool_needs_confirmation(monkeypatch, fake_script):
    monkeypatch.setattr(server, "_policy", None)
    with pytest.raises(Exception, match="confirm=true"):
        server.archicad_script_install("marketplace:zone-area-check")


def test_script_tools_are_registered():
    tools = asyncio.run(server.mcp.list_tools())
    names = {tool.name for tool in tools}
    assert {"archicad_scripts_search", "archicad_script_read", "archicad_script_run",
            "archicad_script_install"} <= names


def test_script_read_through_the_protocol(monkeypatch, fake_script):
    result = asyncio.run(server.mcp.call_tool(
        "archicad_script_read", {"script": "marketplace:zone-area-check"}))
    payload = getattr(result, "structured_content", None) or json.loads(result.content[0].text)
    assert payload["changes"] == "model"
    assert "code" in payload
