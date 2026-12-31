"""Drafting: one layer per sheet, and a mandatory collision check of the annotations."""

from __future__ import annotations

import asyncio
import json

import pytest

from archicad_mcp_hub import drafting, router, server, skills
from archicad_mcp_hub.drafting import SHEET_LAYER_PREFIX


def _payload(result):
    data = getattr(result, "structured_content", None)
    if data is not None:
        return data
    return json.loads(result.content[0].text)


def call(name, arguments=None):
    try:
        return _payload(asyncio.run(server.mcp.call_tool(name, arguments or {})))
    except Exception as exc:  # mcp 2.x raises ToolError instead of returning an error result
        return {"error": str(exc)}


@pytest.fixture(autouse=True)
def point_tools_at_the_fake(archicad, monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_PORT", str(archicad.port))
    yield


def client():
    """A client bound to the fake instance, the way the server's own tools get one."""
    return server._client(0)


# --------------------------------------------------------------------------- #
# Layer names
# --------------------------------------------------------------------------- #
def test_sheet_layer_name_prefixes_and_normalises_the_title():
    assert drafting.sheet_layer_name("План полов") == f"{SHEET_LAYER_PREFIX}План полов"
    assert drafting.sheet_layer_name("  План   полов ") == f"{SHEET_LAYER_PREFIX}План полов"
    assert drafting.sheet_layer_name("") == f"{SHEET_LAYER_PREFIX}Лист"


def test_sheet_layer_name_fits_what_archicad_accepts():
    name = drafting.sheet_layer_name("Очень длинное наименование чертежа " * 3)
    assert len(name) <= drafting.MAX_LAYER_NAME
    assert name.startswith(SHEET_LAYER_PREFIX) and name.endswith("…")


# --------------------------------------------------------------------------- #
# Collisions (pure function)
# --------------------------------------------------------------------------- #
def item(kind, box, text="текст", guid="g"):
    return {"type": kind, "bbox": list(box), "text": text, "id": text, "elementId": guid}


def test_two_texts_on_top_of_each_other_are_a_collision_with_a_move():
    report = drafting.collisions([item("Label", (1, 1, 2, 1.4), "Кухня", "a"),
                                  item("Text", (1.2, 1.05, 2.2, 1.45), "12,1 м²", "b")])
    assert report["ok"] is False and report["collisionCount"] == 1
    collision = report["collisions"][0]
    assert collision["typeA"] == "Label" and collision["typeB"] == "Text"
    assert collision["overlapRatio"] == pytest.approx(0.7, abs=0.05)
    assert collision["severity"] == "error"
    assert collision["suggestion"].startswith("Сдвинуть")
    assert "вниз" in collision["suggestion"] or "вправо" in collision["suggestion"]


def test_dimension_and_leader_lines_may_cross():
    report = drafting.collisions([item("Dimension", (0, 0.8, 3, 1.0), "2400", "d1"),
                                  item("Dimension", (0, 0.85, 3, 1.05), "1200", "d2")])
    assert report["ok"] is True and report["collisions"] == []
    assert report["allowedCrossingCount"] == 1
    assert "могут пересекаться" in report["allowedCrossings"][0]["note"]


def test_dimension_over_a_text_is_still_a_collision():
    report = drafting.collisions([item("Dimension", (0, 0.8, 3, 1.0), "2400", "d"),
                                  item("Label", (1, 0.85, 2, 1.25), "Кухня", "l")])
    assert report["ok"] is False and report["collisionCount"] == 1
    assert report["allowedCrossingCount"] == 0


def test_hatching_and_rooms_are_background_not_errors():
    report = drafting.collisions([item("Hatch", (0, 0, 10, 10), "", "h"),
                                  item("Label", (1, 1, 2, 1.4), "Кухня", "l"),
                                  item("Zone", (0, 0, 5, 5), "1", "z1"),
                                  item("Zone", (4, 0, 9, 5), "2", "z2")])
    assert report["ok"] is True
    assert report["ignored"] >= 2
    assert report["collisions"] == []


def test_tolerance_limit_and_touching_boxes():
    touching = drafting.collisions([item("Text", (0, 0, 1, 1), "a", "a"),
                                    item("Text", (1, 0, 2, 1), "b", "b")])
    assert touching["ok"] is True  # they share an edge, they do not overlap
    small = drafting.collisions([item("Text", (0, 0, 1, 1), "a", "a"),
                                 item("Text", (0.999, 0, 2, 1), "b", "b")], tolerance=0.01)
    assert small["ok"] is True
    limited = drafting.collisions([item("Text", (0, 0, 1, 1), f"t{i}", str(i)) for i in range(6)],
                                  limit=3)
    assert len(limited["collisions"]) == 3 and limited["collisionCount"] > 3


def test_stray_annotations_are_the_ones_outside_the_sheet_layer():
    items = [item("Label", (0, 0, 1, 1), "a", "a"), item("Label", (0, 0, 1, 1), "b", "b")]
    items[0]["layer"] = "Чертёж · План полов"
    items[1]["layer"] = "Стены"
    assert [entry["id"] for entry in drafting.stray_annotations(items, "Чертёж · План полов")] == ["b"]


# --------------------------------------------------------------------------- #
# Layer creation against the fake Archicad
# --------------------------------------------------------------------------- #
def test_ensure_sheet_layer_shows_this_sheet_and_hides_the_others(archicad):
    report = drafting.ensure_sheet_layer(client(), "План полов")
    assert report["layer"] == "Чертёж · План полов"
    assert report["created"] is False
    assert report["hidden"] == ["Чертёж · План мебели"]
    assert report["visible"] == "Чертёж · План полов"
    assert "Чертёж · План мебели" in report["note"]
    layers = {layer["name"]: layer for layer in drafting.layers(client())}
    assert layers["Чертёж · План полов"]["isHidden"] is False
    assert layers["Чертёж · План мебели"]["isHidden"] is True


def test_ensure_sheet_layer_creates_a_missing_layer(archicad):
    report = drafting.ensure_sheet_layer(client(), "План сантехники")
    assert report["created"] is True
    assert report["hidden"] == ["Чертёж · План мебели"]
    names = {layer["name"] for layer in drafting.sheet_layers(client())}
    assert names == {"Чертёж · План полов", "Чертёж · План сантехники", "Чертёж · План мебели"}
    commands = [_command(entry) for entry in _calls()]
    assert "CreateLayers" in commands and "ModifyLayers" in commands


def test_dry_run_plans_the_layer_without_touching_the_project(archicad):
    before = {layer["name"]: layer["isHidden"] for layer in drafting.layers(client())}
    report = drafting.ensure_sheet_layer(client(), "План полов", dry_run=True)
    assert report["dryRun"] is True and report["steps"]
    assert {layer["name"]: layer["isHidden"] for layer in drafting.layers(client())} == before
    assert not any(entry["command"] == "ModifyLayers" for entry in _calls())


def _calls():
    import fake_archicad
    return list(fake_archicad.CALLS)


# --------------------------------------------------------------------------- #
# Reading annotations
# --------------------------------------------------------------------------- #
def test_collect_annotations_filters_by_layer_and_skips_hidden_layers(archicad):
    drafting.ensure_sheet_layer(client(), "План полов")
    everything = drafting.collect_annotations(client())
    assert {item["layer"] for item in everything["items"]} == {"Чертёж · План полов"}
    assert everything["hiddenLayers"] == ["Чертёж · План мебели"]

    drafting.ensure_sheet_layer(client(), "План мебели")
    furniture = drafting.collect_annotations(client(), layer="Чертёж · План мебели")
    assert [item["id"] for item in furniture["items"]] == ["L-9"]
    assert furniture["items"][0]["text"] == "Диван"
    assert furniture["items"][0]["bbox"] == [1.0, 1.0, 2.0, 1.4]


# --------------------------------------------------------------------------- #
# Tools
# --------------------------------------------------------------------------- #
def test_drafting_tools_are_registered():
    names = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
    assert {"archicad_drafting_layer", "archicad_collision_check"} <= names


def test_drafting_layer_tool_prepares_the_sheet_and_reports_collisions(archicad):
    data = call("archicad_drafting_layer", {"sheet": "План полов", "confirm": True})
    assert data["layer"] == "Чертёж · План полов"
    assert data["created"] is False
    assert data["collisions"]["ok"] is False
    assert data["collisions"]["collisionCount"] >= 2  # label/text and label/dimension
    assert "наложений" in data["note"]
    assert "other sheets" not in data["note"]


def test_drafting_layer_tool_dry_run(archicad):
    data = call("archicad_drafting_layer", {"sheet": "План полов", "dry_run": True})
    assert data["dryRun"] is True
    assert "collisions" not in data
    assert data["steps"][0]["command"] == "ModifyLayers"


def test_collision_check_of_one_sheet_and_of_the_project(archicad):
    drafting.ensure_sheet_layer(client(), "План полов")
    sheet = call("archicad_collision_check", {"sheet": "План полов"})
    assert sheet["ok"] is False and sheet["layer"] == "Чертёж · План полов"
    assert sheet["checked"] == 5  # the hatch and two dimensions are on this layer too
    assert sheet["allowedCrossingCount"] == 1  # the two dimension lines cross
    assert sheet["strayCount"] == 0

    whole = call("archicad_collision_check")
    assert whole["layer"] is None
    assert whole["strayCount"] == 0
    assert whole["hiddenLayers"] == ["Чертёж · План мебели"]


def test_collision_check_reports_annotations_outside_the_sheet_layer(archicad):
    drafting.ensure_sheet_layer(client(), "План мебели")
    data = call("archicad_collision_check", {"sheet": "План мебели"})
    assert data["strayCount"] == 0  # the furniture sheet's label sits on its own layer
    other = call("archicad_collision_check", {"sheet": "План полов"})
    assert other["strayCount"] == 0
    assert other["counts"]["Label"] == 1


def test_publishing_is_blocked_by_collisions_and_force_publishes(archicad):
    drafting.ensure_sheet_layer(client(), "План полов")
    blocked = call("archicad_publish", {"publisher_set_name": "Набор", "confirm": True})
    assert "наложение" in blocked["error"]
    assert "Публикация отменена" in blocked["error"]
    assert not any(_command(call) == "PublishPublisherSet" for call in _calls())

    forced = call("archicad_publish", {"publisher_set_name": "Набор", "confirm": True, "force": True})
    assert forced["ok"] is True and forced["collisions"]["ok"] is False
    assert any(_command(call) == "PublishPublisherSet" for call in _calls())

    skipped = call("archicad_publish", {"publisher_set_name": "Набор", "confirm": True,
                                        "check_collisions": False})
    assert skipped["ok"] is True and "collisions" not in skipped


def _command(call):
    return (call.get("parameters") or {}).get("addOnCommandId", {}).get("commandName")


def test_publish_passes_when_the_visible_sheet_has_no_collisions(archicad):
    drafting.ensure_sheet_layer(client(), "План мебели")
    data = call("archicad_publish", {"publisher_set_name": "Набор", "confirm": True})
    assert data["ok"] is True
    assert data["collisions"] == {"ok": True, "collisionCount": 0, "collisions": [],
                                  "allowedCrossingCount": 0}


def test_router_sends_drafting_and_collision_requests_to_the_new_tools():
    plan = router.route("оформи чертёж на отдельном листе А3 - план напольных покрытий")
    assert plan["name"] == "archicad_drafting_layer"
    assert plan["steps"][0]["tool"] == "archicad_drafting_layer"
    assert "archicad_gost_sheet" in {alt["name"] for alt in plan["alternatives"]}

    check = router.route("проверь коллизии на чертеже")
    assert check["name"] == "archicad_collision_check"
    assert router.route("нарисуй лист А3 с рамкой и штампом")["name"] == "archicad_gost_sheet"
    assert router.route("сделай красиво")["path"] == "clarify"


# --------------------------------------------------------------------------- #
# The rule lives in every skill
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name", ["ar-working-drawings", "explanatory-note",
                                  "interior-design-project", "project-documentation"])
def test_every_skill_states_the_layer_and_collision_rule(name):
    text = skills.load_skill(name).content
    assert "коллизи" in text.lower()
    assert "слой" in text.lower()
    assert SHEET_LAYER_PREFIX in text
    assert "archicad_collision_check" in text
