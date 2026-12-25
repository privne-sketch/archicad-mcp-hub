"""Plans: reading a model into rooms and walls, and drawing the sheet.

The model side is tested against a stub client that answers the two Tapir commands
the reader uses, so no Archicad is needed. The drawing side is checked as text
(the SVG), as bytes (the PDF and JPG headers) and by measuring the geometry that
ends up on the page.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from archicad_mcp_hub import plan as pm
from archicad_mcp_hub import server

try:  # PDF and JPEG output need the optional 'plan' extra
    import reportlab  # noqa: F401
    import svglib  # noqa: F401

    HAS_PLAN = True
except ImportError:  # pragma: no cover - depends on the environment
    HAS_PLAN = False

needs_plan = pytest.mark.skipif(not HAS_PLAN, reason="install archicad-mcp-hub[plan]")

# --------------------------------------------------------------------------- #
# Geometry and the plan model
# --------------------------------------------------------------------------- #


def test_area_of_a_square_and_an_l_shape():
    assert pm.polygon_area([(0, 0), (10, 0), (10, 10), (0, 10)]) == pytest.approx(100)
    # L-shape: 10x10 minus the 5x5 corner = 75
    l_shape = [(0, 0), (10, 0), (10, 5), (5, 5), (5, 10), (0, 10)]
    assert abs(pm.polygon_area(l_shape)) == pytest.approx(75)


def test_perimeter_of_a_square():
    assert pm.polygon_perimeter([(0, 0), (10, 0), (10, 10), (0, 10)]) == pytest.approx(40)


def test_plan_from_a_box_and_a_polygon():
    spec = {
        "title": "Тест",
        "rooms": [{"name": "Гостиная", "number": "1", "box": [0, 0, 4, 5], "height": 3.0},
                  {"name": "Санузел", "polygon": [[4, 0], [6, 0], [6, 2], [4, 2]],
                   "category": "мокрое"}],
        "walls": [{"x1": 0, "y1": 0, "x2": 6, "y2": 0, "thickness": 0.37, "kind": "exterior"}],
    }
    plan = pm.plan_from_dict(spec)
    assert plan.total_area == pytest.approx(24.0)
    assert plan.rooms[0].area == pytest.approx(20.0)
    assert plan.rooms[1].fill[1] == "мокрое помещение"
    assert plan.summary()["walls"] == {"exterior": 6.0}


def test_plan_without_geometry_is_refused():
    with pytest.raises(pm.PlanError):
        pm.plan_from_dict({"rooms": [{"name": "Пусто"}]})
    with pytest.raises(pm.PlanError):
        pm.plan_from_dict({"rooms": []})
    with pytest.raises(pm.PlanError):
        pm.plan_from_dict({"walls": [{"x1": 0, "y1": 0, "x2": 1}]})


def test_markdown_explication():
    plan = pm.plan_from_dict({"rooms": [{"name": "Спальня", "number": "2", "box": [0, 0, 3, 4],
                                         "height": 3.0}]})
    text = pm.plan_to_markdown(plan)
    assert "| 2 | Спальня | 12,00 | 3,00 |" in text
    assert "Итого: 1 помещений, 12,00 м²" in text


# --------------------------------------------------------------------------- #
# Reading a model
# --------------------------------------------------------------------------- #

# ZoneDetails as Tapir returns it: polygon + holes, number, category as an object.
ZONES = [
    {"guid": "z1", "name": "Гостиная-кухня", "number": "01", "area": 55.5, "height": 5.0,
     "polygon": {"polygonCoordinates": [[0, 0], [6, 0], [6, 9], [0, 9]]},
     "category": {"name": "Жилая"}},
    {"guid": "z2", "name": "Холл", "number": "02", "area": 11.0},
]
WALLS = [
    {"guid": "w1", "begCoordinate": {"x": 0, "y": 0}, "endCoordinate": {"x": 20, "y": 0},
     "thickness": 0.37, "composite": "Наружная 370"},
    {"guid": "w2", "begCoordinate": {"x": 0, "y": 0}, "endCoordinate": {"x": 0, "y": 10},
     "thickness": 0.19},
]


class StubClient:
    """Answers the two Tapir commands plan_from_archicad uses."""

    def __init__(self, zones=ZONES, walls=WALLS):
        self.zones, self.walls, self.calls = zones, walls, []

    def run(self, name, params=None, *, tapir=False):
        self.calls.append((name, params, tapir))
        if name == "GetElementsByType":
            pool = self.zones if params["elementType"] == "Zone" else self.walls
            return {"elements": [{"elementId": {"guid": item["guid"]}} for item in pool]}
        if name == "GetDetailsOfElements":
            wanted = {item["elementId"]["guid"] for item in params["elements"]}
            details = []
            for kind, pool in (("Zone", self.zones), ("Wall", self.walls)):
                for item in pool:
                    if item["guid"] in wanted:
                        data = dict(item, elementId={"guid": item["guid"]}, type=kind)
                        details.append({"success": True, "data": data})
            return {"elements": details}
        raise AssertionError(f"unexpected command {name}")


def test_only_the_asked_storey_is_read():
    zones = [dict(zone, floorIndex=0) for zone in ZONES]
    zones.append({"guid": "z9", "name": "Парапет", "number": "09",
                  "floorIndex": 1, "polygon": [[0, 0], [1, 0], [1, 1]]})
    plan, _warnings = pm.plan_from_archicad(StubClient(zones=zones), floor=0)
    assert [room.name for room in plan.rooms] == ["Гостиная-кухня", "Холл"]
    plan, _warnings = pm.plan_from_archicad(StubClient(zones=zones), floor=1)
    assert [room.name for room in plan.rooms] == ["Парапет"]


def test_elements_without_a_storey_are_kept():
    # An element that does not say which storey it is on is never dropped.
    plan, _warnings = pm.plan_from_archicad(StubClient(zones=ZONES), floor=7)
    assert len(plan.rooms) == 2


def test_plan_is_read_from_the_model():
    plan, warnings = pm.plan_from_archicad(StubClient())
    assert [room.name for room in plan.rooms] == ["Гостиная-кухня", "Холл"]
    assert plan.rooms[0].area == pytest.approx(54.0)
    assert plan.rooms[0].number == "01" and plan.rooms[0].height == 5.0
    assert plan.walls[0].length == pytest.approx(20.0)
    assert plan.walls[0].composite == "Наружная 370"
    assert plan.summary()["wallLength"] == pytest.approx(30.0)
    # the zone without a polygon is reported, not silently dropped
    assert any("Холл" in warning for warning in warnings)


def test_zone_polygon_accepts_a_list_of_polygons():
    detail = {"floorPlanPolygons": [[[0, 0], [4, 0], [4, 4], [0, 4]],
                                   [[1, 1], [2, 1], [2, 2], [1, 2]]]}
    polygon = pm._zone_polygon(detail)  # the outer boundary, not the hole
    assert pm.polygon_bounds(polygon) == (0, 0, 4, 4)


def test_zone_polygon_falls_back_to_geometry():
    detail = {"geometry": {"polygonCoordinates": [[0, 0], [2, 0], [2, 2]]}}
    assert len(pm._zone_polygon(detail)) == 3


def test_walls_on_the_contour_become_exterior():
    walls = [
        pm.Wall(0, 0, 20, 0, 0.37),      # along the south facade
        pm.Wall(0, 10, 20, 10, 0.37),    # along the north facade
        pm.Wall(5, 0, 5, 6, 0.19),       # a partition that only touches the facade
        pm.Wall(8, 4, 12, 4, 0.19),      # a partition in the middle
    ]
    pm.mark_exterior_walls(walls)
    assert [wall.kind for wall in walls] == ["exterior", "exterior", "partition", "partition"]


def test_a_model_without_zones_says_so():
    plan, warnings = pm.plan_from_archicad(StubClient(zones=[], walls=[]))
    assert plan.rooms == [] and plan.walls == []
    assert warnings == ["No zones or walls found in the model."]


def test_unknown_element_type_becomes_a_warning():
    class Broken(StubClient):
        def run(self, name, params=None, *, tapir=False):
            raise RuntimeError("no such type")

    plan, warnings = pm.plan_from_archicad(Broken())
    assert plan.rooms == []
    assert any("Zone" in warning for warning in warnings)


# --------------------------------------------------------------------------- #
# Drawing
# --------------------------------------------------------------------------- #

HOUSE = {
    "title": "Индивидуальный жилой дом · 20 × 10 м",
    "subtitle": "11 помещений",
    "rooms": [{"name": "Гостиная-кухня", "number": "01", "box": [0, 0, 20, 10],
               "height": 5.0, "category": "гостиная"}],
    "walls": [{"x1": 0, "y1": 0, "x2": 20, "y2": 0, "thickness": 0.37, "kind": "exterior"},
              {"x1": 0, "y1": 10, "x2": 20, "y2": 10, "thickness": 0.37, "kind": "exterior"}],
    "notes": ["Перегородки 190 мм.", "Парапеты 700 мм."],
}


def test_choose_scale_picks_a_standard_one_that_fits():
    assert pm.choose_scale(246, 240, 20, 10) == 100   # 1:50 would need 400 mm
    assert pm.choose_scale(500, 400, 20, 10) == 50    # 1:50 fits here
    assert pm.choose_scale(10, 10, 20, 10) == 1000    # nothing fits: smallest scale


def test_svg_is_a_sheet_in_millimetres():
    svg = pm.to_svg(pm.plan_from_dict(HOUSE))
    assert svg.startswith("<svg")
    assert 'width="420mm"' in svg and 'viewBox="0 0 420 297"' in svg
    assert "Экспликация помещений" in svg
    assert "Индивидуальный жилой дом" in svg
    assert "М 1:100" in svg          # a 20 m house on A3 lands on 1:100
    assert "20,00 м" in svg and "10,00 м" in svg   # overall dimensions
    assert "Лист 1" in svg


def test_paper_is_normalised():
    assert pm.resolve_paper("a3") == "A3"
    assert pm.resolve_paper(" letter ") == "Letter"
    with pytest.raises(pm.PlanError):
        pm.resolve_paper("A0")


def test_small_rooms_get_a_rotated_label():
    spec = {"rooms": [{"name": "Холл запад", "box": [0, 0, 1.2, 10], "height": 3.0}]}
    svg = pm.to_svg(pm.plan_from_dict(spec))
    assert 'transform="rotate(-90)"' in svg


@needs_plan
def test_save_writes_pdf_and_jpg(tmp_path):
    plan = pm.plan_from_dict(HOUSE)
    pdf = pm.save(plan, tmp_path / "plan.pdf")
    assert pdf["format"] == "pdf" and pdf["bytes"] > 1000
    assert (tmp_path / "plan.pdf").read_bytes().startswith(b"%PDF")

    jpg = pm.save(plan, tmp_path / "plan.jpg", dpi=120)
    assert jpg["format"] == "jpg"
    assert jpg["pixels"][0] > 1000
    assert (tmp_path / "plan.jpg").read_bytes()[:2] == b"\xff\xd8"

    svg = pm.save(plan, tmp_path / "plan.svg")
    assert svg["format"] == "svg"

    with pytest.raises(pm.PlanError):
        pm.save(plan, tmp_path / "plan.tif")


# --------------------------------------------------------------------------- #
# The MCP tools
# --------------------------------------------------------------------------- #


def test_plan_read_tool_reports_rooms(monkeypatch):
    monkeypatch.setattr(server, "_client", lambda port=0: StubClient())
    result = server.archicad_plan_read()
    assert result["source"] == "model"
    assert result["summary"]["rooms"] == 2
    assert result["plan"]["rooms"][0]["name"] == "Гостиная-кухня"
    assert result["warnings"]


def test_plan_read_tool_accepts_a_plan_and_renders_markdown():
    result = server.archicad_plan_read(plan=HOUSE, as_markdown=True)
    assert "| 01 | Гостиная-кухня | 200,00 | 5,00 |" in result["markdown"]


@needs_plan
def test_plan_draw_tool_writes_a_sheet(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_PLAN_DIR", str(tmp_path / "sheets"))
    result = server.archicad_plan_draw(plan=HOUSE, output="pdf")
    assert result["format"] == "pdf"
    assert result["path"].startswith(str(tmp_path / "sheets"))
    assert result["rooms"] == 1
    assert result["paper"] == "A3"


def test_plan_draw_tool_rejects_an_unknown_format(tmp_path):
    with pytest.raises(Exception, match="Unknown output"):
        server.archicad_plan_draw(plan=HOUSE, output="tif", path=str(tmp_path / "x.tif"))


@needs_plan
def test_plan_draw_tool_preview_returns_an_image(tmp_path):
    result = server.archicad_plan_draw(plan=HOUSE, output="jpg",
                                       path=str(tmp_path / "p.jpg"), preview=True)
    assert isinstance(result, list) and len(result) == 2
    payload = json.loads(result[1])
    assert payload["format"] == "jpg" and payload["pixels"][0] > 1000


def test_plan_tools_are_registered():
    tools = asyncio.run(server.mcp.list_tools())
    names = {tool.name for tool in tools}
    assert {"archicad_plan_read", "archicad_plan_draw"} <= names


def test_plan_read_through_the_mcp_protocol():
    result = asyncio.run(server.mcp.call_tool(
        "archicad_plan_read", {"plan": HOUSE, "as_markdown": True}))
    payload = getattr(result, "structured_content", None) or json.loads(result.content[0].text)
    assert payload["summary"]["rooms"] == 1
    assert "Экспликация" not in payload["markdown"]
    assert "Гостиная-кухня" in payload["markdown"]
