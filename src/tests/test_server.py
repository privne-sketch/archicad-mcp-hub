"""End-to-end tool tests against a fake Archicad.

The tools are exercised exactly as an MCP client would: through ``mcp.call_tool``.
"""

from __future__ import annotations

import json

import pytest

from archicad_mcp_hub import server


@pytest.fixture(autouse=True)
def reset_caches(monkeypatch, archicad):
    """Point the tools at the fake instance and drop cached policy/journal objects."""
    monkeypatch.setattr(server, "_policy", None)
    monkeypatch.setattr(server, "_journal", None)
    monkeypatch.setenv("ARCHICAD_MCP_PORT", str(archicad.port))
    yield
    monkeypatch.setattr(server, "_policy", None)
    monkeypatch.setattr(server, "_journal", None)


class _Text:
    def __init__(self, text):
        self.text = text


class _Error:
    """Shape of an MCP error result, so tests read both SDK versions the same way."""

    is_error = True
    structured_content = None

    def __init__(self, text):
        self.content = [_Text(text)]


def call(name, arguments=None):
    import asyncio
    try:
        return asyncio.run(server.mcp.call_tool(name, arguments or {}))
    except Exception as exc:  # mcp 2.x raises ToolError instead of returning a result
        return _Error(str(exc))


def payload(result):
    data = getattr(result, "structured_content", None)
    if data is not None:
        return data
    return json.loads(result.content[0].text)


def test_status_lists_the_fake_instance(archicad):
    data = payload(call("archicad_status"))
    ports = [instance["port"] for instance in data["instances"]]
    assert archicad.port in ports
    assert data["catalog"]["total"] >= 900
    assert data["menuActions"] == 1252


def test_search_returns_schemas(archicad):
    data = payload(call("archicad_search_commands", {"query": "create wall", "limit": 3}))
    assert data["commands"][0]["name"] == "CreateWalls"
    assert data["commands"][0]["hasInputSchema"] is True


def test_schema_tool_explains_how_to_call(archicad):
    data = payload(call("archicad_get_command_schema", {"command": "CreateWalls"}))
    assert data["callWith"] == "archicad_run_command"
    assert "wallsData" in data["inputSchema"]["properties"]
    assert data["risk"] == "write"
    assert "example" in data


def test_schema_tool_points_json_api_commands_at_the_right_tool(archicad):
    data = payload(call("archicad_get_command_schema", {"command": "API.GetAllElements"}))
    assert data["callWith"] == "archicad_run_api"


def test_dry_run_touches_nothing(archicad, calls):
    data = payload(call("archicad_run_command", {
        "command": "CreateWalls",
        "params": {"wallsData": [{"begCoordinate": {"x": 0, "y": 0, "z": 0},
                                  "endCoordinate": {"x": 5, "y": 0, "z": 0}}]},
        "dry_run": True,
    }))
    assert data["dryRun"] is True
    assert data["validation"] == "ok"
    assert calls == []


def test_write_is_blocked_without_confirmation(archicad, calls):
    result = call("archicad_run_command", {"command": "CreateWalls", "params": {"wallsData": []}})
    assert getattr(result, "is_error", False) is True
    assert "confirm=true" in result.content[0].text
    assert calls == []


def test_write_runs_with_confirmation(archicad, calls):
    data = payload(call("archicad_run_command", {
        "command": "CreateWalls",
        "params": {"wallsData": [{"begCoordinate": {"x": 0, "y": 0, "z": 0},
                                  "endCoordinate": {"x": 5, "y": 0, "z": 0}}]},
        "confirm": True,
    }))
    assert data["ok"] is True
    assert calls[-1]["parameters"]["addOnCommandParameters"]["wallsData"]


def test_invalid_parameters_are_rejected_before_archicad_sees_them(archicad, calls):
    result = call("archicad_run_command", {
        "command": "CreateWalls", "params": {"wallsData": [], "nonsense": 1},
        "confirm": True,
    })
    assert getattr(result, "is_error", False) is True
    assert "unknown parameter" in result.content[0].text
    assert calls == []


def test_read_only_mode_blocks_writes(archicad, calls, monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_MODE", "read-only")
    monkeypatch.setattr(server, "_policy", None)
    result = call("archicad_run_command", {"command": "CreateWalls", "params": {"wallsData": []},
                                           "confirm": True})
    assert getattr(result, "is_error", False) is True
    assert "read-only" in result.content[0].text
    assert calls == []


def test_json_api_tool_runs_a_plain_command(archicad, calls):
    data = payload(call("archicad_run_api", {"command": "API.GetProductInfo"}))
    assert data["result"]["version"] == 30
    assert calls[-1]["command"] == "API.GetProductInfo"


def test_unknown_command_lists_similar_ones(archicad):
    result = call("archicad_run_command", {"command": "CreateWallz", "params": {}})
    assert getattr(result, "is_error", False) is True
    assert "CreateWalls" in result.content[0].text


def test_model_summary_counts_types(archicad):
    data = payload(call("archicad_model_summary"))
    assert data["project"] == "Test House"
    assert data["elementCount"] == 2
    assert data["byType"] == {"Wall": 1, "Slab": 1}
    assert data["stories"]["last"] == 2


def test_list_elements_returns_rows(archicad):
    data = payload(call("archicad_list_elements", {"limit": 10}))
    assert data["count"] == 2
    assert data["elements"][0]["id"] == "W-01"
    assert data["elements"][0]["type"] == "Wall"


def test_check_model_finds_an_empty_id(archicad):
    data = payload(call("archicad_check_model"))
    assert data["counts"]["emptyIds"] == 1
    assert data["counts"]["duplicateIdGroups"] == 0


def test_curated_wall_tool_requires_confirmation(archicad, calls):
    result = call("archicad_create_walls", {"walls": []})
    assert getattr(result, "is_error", False) is True
    data = payload(call("archicad_create_walls", {
        "walls": [{"begCoordinate": {"x": 0, "y": 0, "z": 0},
                   "endCoordinate": {"x": 3, "y": 0, "z": 0}}],
        "confirm": True,
    }))
    assert data["ok"] is True


def test_delete_is_destructive_and_needs_confirmation(archicad):
    result = call("archicad_delete_elements", {"guids": ["11111111-1111-4111-8111-111111111111"]})
    assert getattr(result, "is_error", False) is True


def test_menu_action_search(archicad):
    data = payload(call("archicad_menu_actions", {"query": "undo", "limit": 5}))
    assert any(action["id"] == 769 for action in data["actions"])


def test_menu_action_runs(archicad, calls):
    data = payload(call("archicad_run_menu_action", {"command_id": 769, "confirm": True}))
    assert data["ok"] is True
    sent = calls[-1]["parameters"]["addOnCommandParameters"]
    assert sent["appCommandId"] == {"commandId": 769}


def test_history_records_what_ran(archicad):
    call("archicad_run_api", {"command": "API.GetProductInfo"})
    data = payload(call("archicad_history", {"limit": 5}))
    assert any(entry["command"] == "API.GetProductInfo" for entry in data["entries"])


def test_undo_uses_the_menu_action(archicad, calls):
    data = payload(call("archicad_undo", {"steps": 1}))
    assert data["undone"] == 1
    assert calls[-1]["parameters"]["addOnCommandParameters"]["appCommandId"]["commandId"] == 769


def test_export_ifc_uses_ifc_file_operation(archicad, calls):
    payload(call("archicad_export_ifc", {"path": "C:/out/model.ifc", "confirm": True}))
    params = calls[-1]["parameters"]
    assert params["addOnCommandId"]["commandName"] == "IFCFileOperation"
    assert params["addOnCommandParameters"]["method"] == "save"
