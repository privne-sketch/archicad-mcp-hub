"""Room schedules: explication, ТЭП and the GOST template through the fake Archicad.

The mechanism follows what commercial add-ons offer (LabPP ТЭП, the МАСТЕРПРОЕКТ
template); the code is clean-room and these tests check it against the public API shapes.
"""

from __future__ import annotations

import asyncio
import json
import zipfile

import pytest

from archicad_mcp_hub import schedules, server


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


@pytest.fixture(autouse=True)
def point_server_at_fake(monkeypatch, archicad, tmp_path):
    monkeypatch.setenv("ARCHICAD_MCP_PORT", str(archicad.port))
    monkeypatch.setenv("ARCHICAD_MCP_GOST_DIR", str(tmp_path / "gost"))
    yield


def _commands(calls):
    return [call["parameters"]["addOnCommandId"]["commandName"] for call in calls
            if call["command"] == "API.ExecuteAddOnCommand"]


# --------------------------------------------------------------------------- #
# Data layer
# --------------------------------------------------------------------------- #
def test_collect_zones_reads_names_categories_floors_and_areas():
    collected = schedules.collect_zones(server._client(0))
    zones = collected["zones"]
    assert [zone["number"] for zone in zones] == ["1", "2", "3", "4"]
    assert [(zone["name"], zone["category"], zone["floor"]) for zone in zones] == [
        ("Гостиная", "Жилые", "1 этаж"), ("Кухня", "Вспомогательные", "1 этаж"),
        ("Спальня", "Жилые", "2 этаж"), ("Коридор", "Коммуникационные", "2 этаж")]
    assert zones[0]["area"] == 22.4 and zones[0]["calculatedArea"] == 21.9
    assert set(collected["categories"]) == {
        "20000000-0000-4000-8000-000000000001", "20000000-0000-4000-8000-000000000003",
        "20000000-0000-4000-8000-000000000004"}
    assert zones[0]["guid"] == "30000000-0000-4000-8000-000000000001"


def test_explication_totals_by_category_and_floor():
    zones = schedules.collect_zones(server._client(0))["zones"]
    report = schedules.explication(zones)
    assert report["count"] == 4 and report["totalArea"] == 58.5
    assert report["byCategory"]["Жилые"] == {"count": 2, "area": 38.7}
    assert report["byCategory"]["Коммуникационные"]["area"] == 7.7
    assert report["byFloor"] == {"1 этаж": {"count": 2, "area": 34.5}, "2 этаж": {"count": 2, "area": 24.0}}
    assert schedules.explication(zones, floor=1)["rows"][0]["number"] == "3"
    assert schedules.explication(zones, area="calculatedArea")["totalArea"] == 57.0
    with pytest.raises(ValueError):
        schedules.explication(zones, area="gross")


def test_tep_indicators_and_groups():
    zones = schedules.collect_zones(server._client(0))["zones"]
    report = schedules.tep(zones, groups={"Площадь жилых помещений, м²": ["Жилые"]})
    assert report["indicators"] == {"Количество помещений": 4, "Общая площадь помещений, м²": 58.5,
                                    "Площадь жилых помещений, м²": 38.7}
    assert report["floorCount"] == 2
    assert schedules.tep([], groups={})["indicators"] == {"Количество помещений": 0,
                                                          "Общая площадь помещений, м²": 0}


# --------------------------------------------------------------------------- #
# Files
# --------------------------------------------------------------------------- #
def test_csv_and_xlsx(tmp_path):
    zones = schedules.collect_zones(server._client(0))["zones"]
    rows = schedules.explication(zones)["rows"]
    csv_file = schedules.write_csv(rows, tmp_path / "explication.csv")
    text = csv_file.read_text(encoding="utf-8-sig")
    assert text.splitlines()[0] == "№ пом.;Наименование помещения;Площадь, м²;Категория;Этаж"
    assert "1;Гостиная;22.4;Жилые;1 этаж" in text
    xlsx = schedules.write_xlsx(rows, tmp_path / "explication.xlsx")
    with zipfile.ZipFile(xlsx) as archive:
        assert "xl/worksheets/sheet1.xml" in archive.namelist()
        sheet = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
        workbook = archive.read("xl/workbook.xml").decode("utf-8")
    assert "<t xml:space=\"preserve\">Гостиная</t>" in sheet
    assert '<c r="C3"><v>22.4</v></c>' in sheet  # row 3 is the first room; numbers stay numbers
    assert 'name="Экспликация"' in workbook


def test_pages_put_the_table_on_a_gost_sheet():
    zones = schedules.collect_zones(server._client(0))["zones"]
    rows = schedules.explication(zones)["rows"]
    pages = schedules.explication_pages(rows, {"designation": "АР-01"}, "A4", "landscape")
    assert len(pages) == 1
    assert "Экспликация помещений" in pages[0] and "Гостиная" in pages[0] and "АР-01" in pages[0]
    assert 'width="297.0mm"' in pages[0]
    many = rows * 8  # 32 rooms do not fit one A4 (20 rows per page)
    assert len(schedules.explication_pages(many)) == 2
    assert "(лист 2)" in schedules.explication_pages(many)[1]


def test_render_writes_every_format(tmp_path):
    from archicad_mcp_hub import plan as plan_module

    zones = schedules.collect_zones(server._client(0))["zones"]
    schedule = schedules.explication(zones)
    assert schedules.render(schedule, "csv", str(tmp_path / "e"), {}) == [str(tmp_path / "e.csv")]
    if not plan_module.backends()["pdf"]:
        pytest.skip("plan extra is not installed")
    files = schedules.render(schedule, "pdf", str(tmp_path / "e"), {"designation": "АР-01"})
    assert files == [str(tmp_path / "e.pdf")] and (tmp_path / "e.pdf").stat().st_size > 1000


# --------------------------------------------------------------------------- #
# Tools
# --------------------------------------------------------------------------- #
def test_explication_tool_writes_csv_and_reads_zones(tmp_path, calls):
    data = _payload(_call("archicad_explication", {"output": "csv"}))
    assert data["count"] == 4 and data["totalArea"] == 58.5
    assert data["files"] == [str(tmp_path / "gost" / "explication.csv")]
    sent = _commands(calls)
    for command in ("GetElementsByType", "GetDetailsOfElements", "GetQuantitiesOfElements",
                    "GetStories", "GetZoneCategories"):
        assert command in sent
    details = next(call for call in calls if call["parameters"]["addOnCommandId"]["commandName"]
                   == "GetDetailsOfElements")
    assert "details" in details["parameters"]["addOnCommandParameters"]["fields"]


def test_explication_tool_draws_a_sheet(tmp_path):
    data = _payload(_call("archicad_explication", {"output": "svg", "floor": 0}))
    assert data["count"] == 2
    assert (tmp_path / "gost" / "explication.svg").read_text(encoding="utf-8").count("<text") > 10


def test_explication_tool_rejects_unknown_output():
    result = _call("archicad_explication", {"output": "docx"})
    assert "Unknown output" in result.content[0].text


def test_tep_tool_reports_without_writing(calls):
    data = _payload(_call("archicad_tep", {}))
    assert data["indicators"]["Общая площадь помещений, м²"] == 58.5
    assert data["indicators"][schedules.TEP_RESIDENTIAL] == 38.7
    assert "SetProjectInfoField" not in _commands(calls)


def test_tep_tool_writes_project_info_fields_with_confirmation(calls):
    result = _call("archicad_tep", {"write": True})
    assert "confirm" in result.content[0].text
    data = _payload(_call("archicad_tep", {"write": True, "confirm": True}))
    assert data["written"] == [
        {"field": schedules.TEP_TOTAL, "value": 58.5},
        {"field": schedules.TEP_RESIDENTIAL, "value": 38.7},
        {"field": schedules.TEP_FLOORS, "value": 2}]
    assert data["missingFields"] == []
    writes = [call["parameters"]["addOnCommandParameters"] for call in calls
              if call["parameters"].get("addOnCommandId", {}).get("commandName") == "SetProjectInfoField"]
    assert [item["projectInfoValue"] for item in writes] == ["58.5", "38.7", "2"]


def test_gost_template_dry_run_plans_without_touching_archicad(calls):
    data = _payload(_call("archicad_gost_template", {"dry_run": True}))
    steps = {step["command"]: step["params"] for step in data["steps"]}
    assert list(steps) == ["CreateZoneCategories", "CreateProjectInfoFields", "CreateLayout"]
    assert len(steps["CreateZoneCategories"]["zoneCategoryDataArray"]) == 5
    assert steps["CreateZoneCategories"]["overwriteExisting"] is False
    assert [item["projectInfoName"] for item in steps["CreateProjectInfoFields"]["projectInfoFields"]] == schedules.TEP_FIELDS
    layout = steps["CreateLayout"]["layoutsData"][0]
    assert (layout["paperWidth"], layout["paperHeight"]) == (297.0, 420.0)  # A3 portrait
    assert layout["layoutParameters"] == {"horizontalSize": 297.0, "verticalSize": 420.0,
                                          "leftMargin": 20.0, "topMargin": 5.0,
                                          "rightMargin": 5.0, "bottomMargin": 5.0}
    assert "CreateLayout" not in _commands(calls)


def test_gost_template_applies_with_confirmation(calls):
    result = _call("archicad_gost_template", {})
    assert "confirm" in result.content[0].text
    data = _payload(_call("archicad_gost_template", {"confirm": True, "sheets": ["A4"],
                                                     "categories": [], "fix_layouts": True}))
    assert data["applied"] is True
    sent = _commands(calls)
    assert "CreateZoneCategories" not in sent and "CreateLayout" in sent
    assert "SetLayoutSettings" in sent  # two existing layouts get the GOST margins
    fix = next(call for call in calls if call["parameters"]["addOnCommandId"]["commandName"]
               == "SetLayoutSettings")
    layouts = fix["parameters"]["addOnCommandParameters"]["layoutsData"]
    assert len(layouts) == 2 and layouts[0]["leftMargin"] == 20 and layouts[0]["rightMargin"] == 5
    created = next(call for call in calls if call["parameters"]["addOnCommandId"]["commandName"] == "CreateLayout")
    assert created["parameters"]["addOnCommandParameters"]["layoutsData"][0]["paperWidth"] == 210.0


def test_gost_template_rejects_unknown_format():
    result = _call("archicad_gost_template", {"sheets": ["A5"], "dry_run": True})
    assert "Unknown format" in result.content[0].text


def test_detail_rows_accepts_both_shapes():
    tapir = {"detailsOfElements": [{"elementId": {"guid": "a"}, "type": "Wall"},
                                   {"error": {"code": 1, "message": "x"}}]}
    legacy = {"elements": [{"success": True, "data": {"elementId": {"guid": "b"}, "type": "Slab"}},
                           {"success": False}]}
    assert [row["type"] for row in server._detail_rows(tapir)] == ["Wall"]
    assert [row["type"] for row in server._detail_rows(legacy)] == ["Slab"]
    assert server._detail_rows(None) == []


def test_check_layout_now_lists_databases_first(calls):
    data = _payload(_call("archicad_gost_check_layout", {}))
    assert data["ok"] is False and len(data["layouts"]) == 2
    assert _commands(calls)[-2:] == ["GetDatabases", "GetLayoutSettings"]
