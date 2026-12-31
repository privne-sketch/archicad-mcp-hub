"""GOST sheets: frame, title block, layout check and room elevations.

Everything here is a clean-room implementation of public standards; the tests check the
geometry, the rendered sheet and the path through MCP against the fake Archicad.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from archicad_mcp_hub import gost, server


@pytest.fixture(autouse=True)
def point_server_at_fake(monkeypatch, archicad):
    """The tools talk to the fake instance, exactly as test_server.py does."""
    monkeypatch.setenv("ARCHICAD_MCP_PORT", str(archicad.port))
    yield


def _call(name, arguments):
    try:
        return asyncio.run(server.mcp.call_tool(name, arguments))
    except Exception as exc:  # mcp 2.x raises ToolError instead of returning a result
        class _Error:
            is_error = True
            structured_content = None

            def __init__(self, text):
                self.content = [type("_Text", (), {"text": text})()]

        return _Error(str(exc))


def _payload(result):
    data = getattr(result, "structured_content", None)
    if data is not None:
        return data
    return json.loads(result.content[0].text)


# --------------------------------------------------------------------------- #
# Geometry
# --------------------------------------------------------------------------- #
def test_formats_and_orientations():
    assert gost.paper_size("A3") == (420.0, 297.0)  # landscape by default
    assert gost.paper_size("A3", "portrait") == (297.0, 420.0)
    assert gost.paper_size("A4") == (297.0, 210.0)
    assert gost.paper_size("A4", "portrait") == (210.0, 297.0)
    with pytest.raises(ValueError):
        gost.paper_size("A5")


def test_format_detection_in_both_orientations():
    assert gost.detect_format(420, 297) == "A3"
    assert gost.detect_format(297, 420) == "A3"
    assert gost.detect_format(400, 300) is None


def test_title_block_geometry():
    block = gost.title_block("3")
    assert (block["width"], block["height"]) == (185.0, 55.0)
    assert block["fields"]["designation"]["w"] == 120.0
    small = gost.title_block("6")
    assert (small["width"], small["height"]) == (70.0, 14.0)
    with pytest.raises(ValueError):
        gost.title_block("9")


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #
def test_svg_contains_frame_stamp_and_fields(tmp_path):
    target = tmp_path / "sheet.svg"
    result = gost.render_sheet("A3", "landscape", "3", {
        "designation": "АР-01", "name": "План 1 этажа", "organization": "Студия",
        "stage": "Р", "sheet": "2", "sheets": "5",
    }, output="svg", path=str(target))
    svg = target.read_text(encoding="utf-8")
    assert result["sizeMm"] == [420.0, 297.0]
    assert 'width="420.0mm"' in svg and 'height="297.0mm"' in svg
    assert "План 1 этажа" in svg and "АР-01" in svg
    assert svg.count('stroke-width="1"') >= 2  # рамка и основная надпись
    assert "Разработал" in svg and "Утвердил" in svg
    # Рамка: 20 мм слева, 5 мм с остальных сторон.
    assert 'x="20.0" y="5.0"' in svg


def test_svg_form6(tmp_path):
    target = tmp_path / "sheet6.svg"
    gost.render_sheet("A4", "portrait", "6", {"designation": "АР-02", "sheet": "3"},
                      output="svg", path=str(target))
    svg = target.read_text(encoding="utf-8")
    assert "АР-02" in svg and 'width="210.0mm"' in svg


def test_pdf_when_the_plan_extra_is_installed(tmp_path):
    from archicad_mcp_hub import plan as plan_module

    if not plan_module.backends()["pdf"]:
        pytest.skip("plan extra is not installed")
    target = tmp_path / "sheet.pdf"
    result = gost.render_sheet("A3", "landscape", "3", {"name": "План"},
                               output="pdf", path=str(target))
    assert target.stat().st_size > 1000
    assert result["path"].endswith(".pdf")


# --------------------------------------------------------------------------- #
# Layout check
# --------------------------------------------------------------------------- #
def test_check_layout_flags_margins_and_format():
    settings = {"layoutSettings": [
        {"layoutName": "Лист 1", "horizontalSize": 420, "verticalSize": 297,
         "leftMargin": 20, "rightMargin": 5, "topMargin": 5, "bottomMargin": 5},
        {"layoutName": "Лист 2", "horizontalSize": 400, "verticalSize": 300,
         "leftMargin": 10, "rightMargin": 5, "topMargin": 5, "bottomMargin": 5},
    ]}
    report = gost.check_layout(settings)
    assert report["layouts"][0]["issues"] == []
    assert report["layouts"][0]["format"] == "A3"
    assert report["layouts"][1]["format"] is None
    assert any("левое поле" in problem["issue"] for problem in report["problems"])
    assert report["ok"] is False


# --------------------------------------------------------------------------- #
# MCP tools
# --------------------------------------------------------------------------- #
def test_gost_tools_are_registered():
    names = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
    assert {"archicad_gost_sheet", "archicad_gost_title_block",
            "archicad_gost_check_layout", "archicad_room_elevations"} <= names


def test_gost_sheet_tool_writes_a_file(archicad, tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_GOST_DIR", str(tmp_path))
    data = _payload(_call("archicad_gost_sheet", {
        "sheet_format": "A3", "form": "3", "output": "svg",
        "fields": {"name": "План этажа", "designation": "АР-01"},
    }))
    assert data["format"] == "A3"
    assert data["path"].startswith(str(tmp_path))
    assert data["titleBlock"]["width"] == 185.0


def test_gost_sheet_rejects_unknown_format():
    result = _call("archicad_gost_sheet", {"sheet_format": "A5"})
    assert "Unknown format" in result.content[0].text


def test_gost_title_block_tool():
    data = _payload(_call("archicad_gost_title_block", {"form": "6"}))
    assert data["width"] == 70.0 and "sheets" in data["fields"]


def test_gost_check_layout_tool_reads_the_project(archicad, calls):
    data = _payload(_call("archicad_gost_check_layout", {}))
    assert data["ok"] is False
    assert [item["name"] for item in data["layouts"]] == ["Лист 1", "Лист 2"]
    assert calls[-1]["command"] == "API.ExecuteAddOnCommand"
    assert calls[-1]["parameters"]["addOnCommandId"]["commandName"] == "GetLayoutSettings"


# --------------------------------------------------------------------------- #
# Room elevations
# --------------------------------------------------------------------------- #
ROOMS = [{"points": [[0, 0], [5, 0], [5, 4], [0, 4], [0, 0]], "name": "Кухня"}]


def test_room_elevations_dry_run_touches_nothing(archicad, calls):
    data = _payload(_call("archicad_room_elevations",
                          {"rooms": ROOMS, "dry_run": True}))
    assert data["dryRun"] is True
    assert data["command"] == "CreateInteriorElevations"
    assert not any(c["parameters"]["addOnCommandId"]["commandName"] == "CreateInteriorElevations"
                   for c in calls)


def test_room_elevations_needs_confirmation(archicad, calls):
    result = _call("archicad_room_elevations", {"rooms": ROOMS})
    assert "confirm" in result.content[0].text
    assert not any(c["parameters"]["addOnCommandId"]["commandName"] == "CreateInteriorElevations"
                   for c in calls)


def test_room_elevations_create_and_name(archicad, calls):
    data = _payload(_call("archicad_room_elevations",
                          {"rooms": ROOMS, "confirm": True}))
    assert len(data["created"]) == 2
    assert data["segmentNames"] == ["Кухня"]
    names = [c["parameters"]["addOnCommandId"]["commandName"] for c in calls]
    assert "CreateInteriorElevations" in names and "SetInteriorElevationsDetails" in names
    details = next(c for c in calls
                   if c["parameters"]["addOnCommandId"]["commandName"] == "SetInteriorElevationsDetails")
    segments = details["parameters"]["addOnCommandParameters"]["interiorElevationsWithDetails"]
    assert segments[0]["details"]["segments"] == [{"segmentIndex": 0, "name": "Кухня"}]


def test_room_elevations_rejects_a_room_without_points(archicad):
    result = _call("archicad_room_elevations", {"rooms": [{"name": "Пустая"}], "confirm": True})
    assert "two points" in result.content[0].text
