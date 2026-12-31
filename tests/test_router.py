"""The router: one call decides how a task is done - tool, commands, script, menu or vision.

Candidates come from the real catalogue and script index; Archicad is the fake.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from archicad_mcp_hub import catalog, router, scripts, server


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
def point_server_at_fake(monkeypatch, archicad):
    monkeypatch.setenv("ARCHICAD_MCP_PORT", str(archicad.port))
    yield


def _route(text, vision=False):
    menu = server._menu_catalog()

    def menu_search(word):
        return {"actions": [{"id": int(key), "title": item["title"]} for key, item in menu.items()
                            if word in item.get("title", "").lower()][:3]}

    return router.route(
        text,
        catalog_search=lambda query, limit=8: catalog.default_catalog().search(query, limit=limit),
        scripts_find=lambda query, limit=5: scripts.find(query, limit=limit),
        menu_search=menu_search,
        desktop_enabled=lambda: vision,
    )


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
def test_parse_russian_task_with_room_floor_and_sheet():
    task = router.parse("Построй стены комнаты 5 на 4 метра на втором этаже, лист А3")
    assert task.language == "ru" and task.action == "create"
    assert "wall" in task.objects and task.container == "zone"
    assert task.dimensions == [5.0, 4.0] and task.floor == 1 and task.sheet_format == "A3"


def test_parse_english_task_with_count_and_numeric_floor():
    task = router.parse("Please create 10 columns on floor 3")
    assert task.language == "en" and task.action == "create" and "column" in task.objects
    assert task.count == 10 and task.floor == 2 and task.dimensions == []


def test_parse_measurements_do_not_build_and_ui_words_are_flagged():
    task = router.parse("поставь размеры на стены")
    assert task.action == "dimension" and "dimension" in task.objects
    assert router.parse("открой диалог настроек и поставь галочку").ui_only is True
    assert router.parse("сделай экспликацию помещений").action == "schedule"
    assert router.parse("покажи 3D").action == "view"
    assert router.parse("что ты умеешь").action == "help"


# --------------------------------------------------------------------------- #
# Decisions
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("text, path, name", [
    ("Построй стены комнаты 5 на 4 метра", "tool", "archicad_create_walls"),
    ("создай 10 колонн", "tool", "archicad_create_columns"),
    ("покажи список дверей", "tool", "archicad_list_elements"),
    ("сколько стен в проекте?", "tool", "archicad_list_elements"),
    ("сделай экспликацию помещений", "tool", "archicad_explication"),
    ("посчитай ТЭП здания", "tool", "archicad_tep"),
    ("экспортируй в IFC", "tool", "archicad_export_ifc"),
    ("сохрани в PDF", "tool", "archicad_publish"),
    ("оформи лист А3 по ГОСТ", "tool", "archicad_gost_sheet"),
    ("примени шаблон ГОСТ", "tool", "archicad_gost_template"),
    ("проверь листы по ГОСТ", "tool", "archicad_gost_check_layout"),
    ("сделай развёртки стен комнаты 4 на 3", "tool", "archicad_room_elevations"),
    ("отмени последнее действие", "tool", "archicad_undo"),
    ("удали все пустые зоны", "tool", "archicad_delete_elements"),
    ("покажи план", "tool", "archicad_plan_read"),
    ("что ты умеешь", "tool", "archicad_status"),
    ("покажи 3D", "menu", "Show All in 3D"),
    ("преврати зоны в стены и перекрытия", "script", "Zones to Walls and Slabs"),
    ("создай лестницу", "commands", "CreateStairs"),
    ("поставь двери", "commands", "CreateDoors"),
    ("поставь размеры на стены", "commands", None),
    ("открой диалог настроек и поставь галочку", "desktop", None),
])
def test_route_picks_the_expected_mechanism(text, path, name):
    plan = _route(text)
    assert plan["path"] == path, plan
    if name:
        assert plan["name"] == name, plan
    assert plan["steps"] and plan["cost"]["modelCalls"] >= 1
    if plan["alternatives"]:
        assert {"path", "score", "coverage", "why"} <= set(plan["alternatives"][0])


def test_wall_plan_has_arguments_floor_hint_and_cost():
    plan = _route("Построй стены комнаты 5 на 4 метра на втором этаже")
    walls = plan["steps"][0]["arguments"]["walls"]
    assert len(walls) == 4 and walls[0]["begCoordinate"] == {"x": 0.0, "y": 0.0, "z": 0}
    assert walls[1]["endCoordinate"] == {"x": 5.0, "y": 4.0, "z": 0}
    assert plan["cost"] == {"modelCalls": 1, "archicadCalls": 1, "estTokens": 400, "reliability": 0.95}
    assert "storey 2" in plan["note"]
    assert plan["executeWith"] == "archicad_run_plan"


def test_missing_input_is_listed_not_guessed():
    plan = _route("создай 10 колонн")
    assert plan["needsInput"]
    assert plan["steps"][0]["arguments"] == {}


def test_vision_is_the_fallback_only_when_needed():
    off = _route("открой диалог настроек и поставь галочку")
    assert off["path"] == "desktop" and off["score"] == 0.0 and "not enabled" in off["name"]
    on = _route("открой диалог настроек и поставь галочку", vision=True)
    assert on["path"] == "desktop" and on["score"] > 0 and len(on["steps"]) == 2
    assert "interface" in on["reason"]
    # With vision on, a task the API covers still goes to the API.
    assert _route("Построй стены комнаты 5 на 4", vision=True)["path"] == "tool"


def test_unreadable_task_asks_instead_of_guessing():
    plan = _route("ну давай как в прошлый раз")
    assert plan["path"] == "clarify" and plan["steps"][0]["ask"]
    assert plan["executeWith"].startswith("archicad_voice_ask")


def test_execute_plan_runs_steps_and_stops_at_failure():
    calls = []

    def run_tool(name, arguments):
        calls.append(("tool", name))
        return {"ok": True}

    def run_command(name, params):
        calls.append(("command", name))
        return {"ok": False, "error": "boom"} if name == "Bad" else {"ok": True}

    result = router.execute_plan([{"tool": "a", "arguments": {}}, {"command": "Good", "params": {}},
                                  {"command": "Bad", "params": {}}, {"command": "Never", "params": {}},
                                  {"script": "s"}], run_tool, run_command)
    assert result["ok"] is False and result["failed"] == {"command": "Bad", "params": {}}
    assert calls == [("tool", "a"), ("command", "Good"), ("command", "Bad")]
    assert result["pending"] == [{"command": "Never", "params": {}}, {"script": "s"}]  # not run: after the failure
    assert router.execute_plan([], None, None)["ok"] is True


# --------------------------------------------------------------------------- #
# Tools
# --------------------------------------------------------------------------- #
def test_route_and_execute_a_read_task(calls):
    data = _payload(_call("archicad_route", {"task": "покажи список дверей", "execute": True}))
    assert data["path"] == "tool" and data["executed"] is True
    assert data["result"]["ok"] is True and data["result"]["results"][0]["step"]["tool"] == "archicad_list_elements"
    assert calls[-1]["parameters"]["addOnCommandId"]["commandName"] == "GetElementsByType"
    assert calls[-1]["parameters"]["addOnCommandParameters"] == {"elementType": "Door"}


def test_route_executes_writes_only_with_confirmation(calls):
    refused = _payload(_call("archicad_route", {"task": "построй стены комнаты 5 на 4", "execute": True}))
    assert refused["result"]["ok"] is False and "confirm" in refused["result"]["error"]
    assert not any(c["parameters"].get("addOnCommandId", {}).get("commandName") == "CreateWalls" for c in calls)
    done = _payload(_call("archicad_route", {"task": "построй стены комнаты 5 на 4", "execute": True,
                                             "confirm": True}))
    assert done["result"]["ok"] is True
    created = next(c for c in calls if c["parameters"].get("addOnCommandId", {}).get("commandName") == "CreateWalls")
    assert len(created["parameters"]["addOnCommandParameters"]["wallsData"]) == 4


def test_route_reports_command_plans_that_need_parameters():
    data = _payload(_call("archicad_route", {"task": "создай зону 3 на 3", "execute": True, "confirm": True}))
    assert data["path"] == "commands" and data["result"]["ok"] is False
    assert "archicad_get_command_schema" in data["result"]["note"]


def test_route_rejects_empty_task():
    result = _call("archicad_route", {"task": "  "})
    assert "task is empty" in result.content[0].text


def test_run_plan_and_voice_task(monkeypatch, calls):
    data = _payload(_call("archicad_run_plan", {"steps": [{"command": "GetProjectInfo", "params": {}},
                                                           {"menu_action": 1805}]}))
    assert data["ok"] is True and data["pending"] == [{"menu_action": 1805}]
    monkeypatch.setattr(server.voice_module, "listen", lambda timeout_s: {"text": "покажи список дверей"})
    heard = _payload(_call("archicad_voice_task", {"timeout_s": 1, "execute": True}))
    assert heard["text"] == "покажи список дверей" and heard["plan"]["path"] == "tool"
    assert heard["result"]["ok"] is True
    monkeypatch.setattr(server.voice_module, "listen", lambda timeout_s: {"timedOut": True, "text": ""})
    silent = _payload(_call("archicad_voice_task", {"timeout_s": 1}))
    assert silent == {"timedOut": True, "text": "", "plan": None}


def test_router_tools_are_registered():
    names = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
    assert {"archicad_route", "archicad_run_plan", "archicad_voice_task"} <= names
    assert set(server._ROUTED_TOOLS) == set(router.TOOLS)
