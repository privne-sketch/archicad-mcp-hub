"""Surface quantities (GetSurfaceQuantitiesOfElements) and the finish schedule."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from archicad_mcp_hub import router, schedules, server

WALL = "11111111-1111-4111-8111-111111111111"
SLAB = "22222222-2222-4222-8222-222222222222"


def _payload(result):
    data = getattr(result, "structured_content", None)
    if data is not None:
        return data
    return json.loads(result.content[0].text)


def call(name, arguments=None):
    try:
        return _payload(asyncio.run(server.mcp.call_tool(name, arguments or {})))
    except Exception as exc:
        return {"error": str(exc)}


@pytest.fixture(autouse=True)
def point_tools_at_the_fake(archicad, monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_PORT", str(archicad.port))
    yield


def client():
    return server._client(0)


# --------------------------------------------------------------------------- #
# Collector
# --------------------------------------------------------------------------- #
def test_attribute_names_resolve_guids_to_names(archicad):
    surfaces = schedules.attribute_names(client(), "GetSurfaces", "surfaces")
    materials = schedules.attribute_names(client(), "GetBuildingMaterials", "buildingMaterials")
    assert surfaces["70000000-0000-4000-8000-000000000001"] == "Кирпич лицевой"
    assert materials["80000000-0000-4000-8000-000000000001"] == "Керамический кирпич"


def test_collect_surfaces_reads_every_pair_of_element(archicad):
    collected = schedules.collect_surfaces(client(), ("Wall", "Slab"))
    assert collected["types"] == {"Wall": 1, "Slab": 1}
    wall = next(item for item in collected["elements"] if item["type"] == "Wall")
    assert wall["elementId"] == WALL
    assert [(row["material"], row["surface"], row["area"]) for row in wall["surfaces"]] == [
        ("Керамический кирпич", "Кирпич лицевой", 18.4),
        ("Газобетон", "Штукатурка", 6.2),
    ]
    assert wall["area"] == pytest.approx(24.6)
    slab = next(item for item in collected["elements"] if item["type"] == "Slab")
    assert slab["surfaces"][0]["surface"] == ""  # a GDL-defined surface has no attribute
    assert collected["surfaceAttributes"] == 2 and collected["materialAttributes"] == 2
    assert collected["errors"] == [] and collected["missing"] == []


def test_cover_elements_can_be_switched_off(archicad, calls):
    schedules.collect_surfaces(client(), ("Wall",), subtract_coverings=False)
    asked = [call for call in calls
             if (call.get("parameters") or {}).get("addOnCommandId", {}).get("commandName")
             == "GetSurfaceQuantitiesOfElements"]
    assert asked and asked[-1]["parameters"]["addOnCommandParameters"]["coverElements"] == []

    schedules.collect_surfaces(client(), ("Wall",))
    again = [call for call in calls
             if (call.get("parameters") or {}).get("addOnCommandId", {}).get("commandName")
             == "GetSurfaceQuantitiesOfElements"]
    assert "coverElements" not in again[-1]["parameters"]["addOnCommandParameters"]


def test_elements_without_a_body_are_reported_not_lost(archicad):
    collected = schedules.collect_surfaces(client(), ("Column",))
    assert collected["elements"] == []  # the fake has no columns
    fake = schedules.collect_surfaces(client(), ("Wall",))
    assert fake["missing"] == [] and fake["errors"] == []


def test_finish_schedule_aggregates_by_material_and_surface(archicad):
    collected = schedules.collect_surfaces(client(), ("Wall", "Slab"))
    schedule = schedules.finish_schedule(collected)
    assert schedule["title"] == "Ведомость отделки"
    assert schedule["columns"] == schedules.FINISH_COLUMNS
    assert [(row["material"], row["surface"], row["area"]) for row in schedule["rows"]] == [
        ("Газобетон", "—", 40.0), ("Керамический кирпич", "Кирпич лицевой", 18.4),
        ("Газобетон", "Штукатурка", 6.2),
    ]
    assert schedule["rows"][0]["elements"] == 1 and schedule["rows"][0]["types"] == "Slab"
    assert schedule["totalArea"] == pytest.approx(64.6)
    assert schedule["elementCount"] == 2
    assert "открытые" in schedule["note"]


# --------------------------------------------------------------------------- #
# Tools
# --------------------------------------------------------------------------- #
def test_surface_tools_are_registered():
    names = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
    assert {"archicad_surface_quantities", "archicad_finish_schedule"} <= names


def test_surface_quantities_tool_resolves_names(archicad):
    data = call("archicad_surface_quantities")
    assert data["types"]["Wall"] == 1
    assert data["schedule"]["totalArea"] == pytest.approx(64.6)
    wall = data["elements"][0]
    assert wall["surfaces"][0]["material"] == "Керамический кирпич"
    assert data["elementTypes"] == ["Wall", "Slab", "Column", "Beam"]


def test_surface_quantities_tool_reads_one_type_and_honours_the_limit(archicad):
    data = call("archicad_surface_quantities", {"element_type": "Slab"})
    assert data["types"] == {"Slab": 1}
    assert data["schedule"]["rows"][0]["material"] == "Газобетон"
    limited = call("archicad_surface_quantities", {"limit": 1})
    assert len(limited["elements"]) == 1


def test_finish_schedule_writes_csv_xlsx_and_a_sheet(archicad, tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_GOST_DIR", str(tmp_path))
    csv_data = call("archicad_finish_schedule", {"output": "csv"})
    assert csv_data["files"] and Path(csv_data["files"][0]).name == "finish.csv"
    text = Path(csv_data["files"][0]).read_text(encoding="utf-8-sig")
    assert "Материал" in text and "Кирпич лицевой" in text

    xlsx = call("archicad_finish_schedule", {"output": "xlsx", "path": str(tmp_path / "отделка")})
    assert xlsx["files"][0].endswith(".xlsx")
    assert Path(xlsx["files"][0]).read_bytes()[:2] == b"PK"

    svg = call("archicad_finish_schedule", {"output": "svg", "path": str(tmp_path / "лист"),
                                            "sheet_format": "A3"})
    assert svg["files"][0].endswith(".svg")
    body = Path(svg["files"][0]).read_text(encoding="utf-8")
    assert "Ведомость отделки" in body and "Кирпич лицевой" in body
    assert "420" in body  # A3 landscape


def test_finish_schedule_refuses_an_unknown_output(archicad):
    data = call("archicad_finish_schedule", {"output": "docx"})
    assert "Unknown output" in data["error"]


def test_router_sends_finish_questions_to_the_schedule(archicad):
    plan = router.route("сделай ведомость отделки по материалам")
    assert plan["name"] == "archicad_finish_schedule"
    areas = router.route("какие площади поверхностей у стен?")
    assert areas["name"] in {"archicad_surface_quantities", "archicad_finish_schedule"}
    assert "archicad_surface_quantities" in {alt["name"] for alt in areas["alternatives"]} | {
        areas["name"]}
    assert router.route("сделай экспликацию помещений")["name"] == "archicad_explication"
