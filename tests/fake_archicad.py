"""A fake Archicad: enough of the JSON API to test the server without Archicad."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ELEMENTS = [
    {"elementId": {"guid": "11111111-1111-4111-8111-111111111111"}},
    {"elementId": {"guid": "22222222-2222-4222-8222-222222222222"}},
]

DETAILS = [
    {
        "success": True,
        "data": {
            "elementId": {"guid": "11111111-1111-4111-8111-111111111111"},
            "type": "Wall",
            "id": "W-01",
            "floorIndex": 0,
            "layerIndex": 1,
        },
    },
    {
        "success": True,
        "data": {
            "elementId": {"guid": "22222222-2222-4222-8222-222222222222"},
            "type": "Slab",
            "id": "",
            "floorIndex": 1,
            "layerIndex": 2,
        },
    },
]

LAYOUTS = [
    {"databaseId": {"guid": "10000000-0000-4000-8000-000000000001"}, "name": "Лист 1",
     "horizontalSize": 420, "verticalSize": 297,
     "leftMargin": 20, "rightMargin": 5, "topMargin": 5, "bottomMargin": 5},
    {"databaseId": {"guid": "10000000-0000-4000-8000-000000000002"}, "name": "Лист 2",
     "horizontalSize": 400, "verticalSize": 300,
     "leftMargin": 10, "rightMargin": 10, "topMargin": 10, "bottomMargin": 10},
]

STORIES = [{"index": 0, "floorId": 0, "name": "1 этаж", "level": 0.0, "height": 3.0},
           {"index": 1, "floorId": 1, "name": "2 этаж", "level": 3.0, "height": 3.0}]

ZONE_CATEGORIES = {
    "20000000-0000-4000-8000-000000000001": {"name": "Жилые", "categoryCode": "Ж"},
    "20000000-0000-4000-8000-000000000003": {"name": "Вспомогательные", "categoryCode": "В"},
    "20000000-0000-4000-8000-000000000004": {"name": "Коммуникационные", "categoryCode": "К"},
}

# Four rooms: two on the first storey (22.4 + 12.1), two on the second (16.3 + 7.7).
ZONES = [
    {"elementId": {"guid": "30000000-0000-4000-8000-000000000001"}},
    {"elementId": {"guid": "30000000-0000-4000-8000-000000000002"}},
    {"elementId": {"guid": "30000000-0000-4000-8000-000000000003"}},
    {"elementId": {"guid": "30000000-0000-4000-8000-000000000004"}},
]
ZONE_DETAILS = [
    {"elementId": ZONES[0]["elementId"], "floorIndex": 0,
     "details": {"name": "Гостиная", "numberStr": "1",
                 "categoryAttributeId": {"guid": "20000000-0000-4000-8000-000000000001"}}},
    {"elementId": ZONES[1]["elementId"], "floorIndex": 0,
     "details": {"name": "Кухня", "numberStr": "2",
                 "categoryAttributeId": {"guid": "20000000-0000-4000-8000-000000000003"}}},
    {"elementId": ZONES[2]["elementId"], "floorIndex": 1,
     "details": {"name": "Спальня", "numberStr": "3",
                 "categoryAttributeId": {"guid": "20000000-0000-4000-8000-000000000001"}}},
    {"elementId": ZONES[3]["elementId"], "floorIndex": 1,
     "details": {"name": "Коридор", "numberStr": "4",
                 "categoryAttributeId": {"guid": "20000000-0000-4000-8000-000000000004"}}},
]
ZONE_QUANTITIES = [
    {"area": 22.4, "netArea": 22.4, "calculatedArea": 21.9, "perimeter": 19.2, "volume": 62.7},
    {"area": 12.1, "netArea": 12.1, "calculatedArea": 11.6, "perimeter": 14.0, "volume": 33.9},
    {"area": 16.3, "netArea": 16.3, "calculatedArea": 15.8, "perimeter": 16.2, "volume": 45.6},
    {"area": 7.7, "netArea": 7.7, "calculatedArea": 7.7, "perimeter": 11.8, "volume": 21.6},
]

PROJECT_INFO_FIELDS = [
    {"projectInfoId": "tep_total", "projectInfoName": "ТЭП.Общая площадь помещений, м²", "projectInfoValue": ""},
    {"projectInfoId": "tep_res", "projectInfoName": "ТЭП.Площадь жилых помещений, м²", "projectInfoValue": ""},
    {"projectInfoId": "tep_floors", "projectInfoName": "ТЭП.Этажность", "projectInfoValue": ""},
]

CALLS: list[dict] = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silence test output
        pass

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length) or b"{}")
        CALLS.append(payload)
        response = dispatch(payload)
        body = json.dumps(response).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def dispatch(payload: dict) -> dict:
    command = payload.get("command")
    params = payload.get("parameters") or {}

    if command == "API.IsAlive":
        return {"succeeded": True, "result": {"isAlive": True}}
    if command == "API.GetProductInfo":
        return {"succeeded": True, "result": {
            "version": 30, "buildNumber": 3001, "languageCode": "INT"}}

    if command == "API.ExecuteAddOnCommand":
        name = (params.get("addOnCommandId") or {}).get("commandName", "")
        params = params.get("addOnCommandParameters") or {}
        if name == "GetProjectInfo":
            return {"succeeded": True, "result": {"projectName": "Test House",
                                                  "projectPath": "C:/models/test.pln"}}
        if name == "GetAllElements":
            return {"succeeded": True, "result": {"elements": ELEMENTS}}
        if name == "GetSelectedElements":
            return {"succeeded": True, "result": {"elements": []}}
        if name == "GetStories":
            return {"succeeded": True, "result": {"firstStory": 0, "lastStory": 2, "actStory": 0,
                                                  "stories": STORIES}}
        if name == "GetDetailsOfElements":
            if "details" in (params.get("fields") or []):
                return {"succeeded": True, "result": {"detailsOfElements": ZONE_DETAILS}}
            # Both shapes, as old tests read the legacy one and the tools accept either.
            return {"succeeded": True, "result": {
                "elements": DETAILS,
                "detailsOfElements": [{"elementId": item["data"]["elementId"], **{
                    key: value for key, value in item["data"].items() if key != "elementId"}}
                    for item in DETAILS]}}
        if name == "GetQuantitiesOfElements":
            asked = params.get("elements") or []
            if any(item.get("elementId", {}).get("guid") == ZONES[0]["elementId"]["guid"] for item in asked):
                return {"succeeded": True, "result": {"quantitiesOfElements": [
                    {"type": "Zone", "quantities": quantity, "composites": []}
                    for quantity in ZONE_QUANTITIES]}}
            return {"succeeded": True, "result": {}}
        if name == "CreateWalls":
            return {"succeeded": True, "result": {
                "createdElements": [{"elementId": {"guid": "33333333-3333-4333-8333-333333333333"}}]}}
        if name == "GetDatabases":
            return {"succeeded": True, "result": {"databases": [
                {"type": "Layout", **{key: value for key, value in layout.items()
                                      if key in ("databaseId", "name")}} for layout in LAYOUTS]}}
        if name == "GetLayoutSettings":
            asked = [item.get("databaseId", {}).get("guid") for item in params.get("layoutDatabaseIds") or []]
            if not asked:
                return {"succeeded": False, "error": {"code": 1, "message": "layoutDatabaseIds is required"}}
            return {"succeeded": True, "result": {"layoutSettings": [
                {**{key: value for key, value in layout.items() if key != "name"}, "layoutName": layout["name"]}
                for layout in LAYOUTS if layout["databaseId"]["guid"] in asked]}}
        if name == "SetLayoutSettings":
            return {"succeeded": True, "result": {"executionResults": []}}
        if name == "CreateLayout":
            return {"succeeded": True, "result": {"databases": [
                {"type": "Layout", "databaseId": {"guid": "40000000-0000-4000-8000-000000000001"},
                 "name": (item or {}).get("layoutName", "")} for item in params.get("layoutsData") or []]}}
        if name == "GetZoneCategories":
            asked = [item.get("attributeId", {}).get("guid") for item in params.get("attributeIds") or []]
            return {"succeeded": True, "result": {"zoneCategories": [
                {"attributeId": {"guid": guid}, "index": index + 1, **ZONE_CATEGORIES[guid]}
                for index, guid in enumerate(ZONE_CATEGORIES) if guid in asked]}}
        if name == "CreateZoneCategories":
            return {"succeeded": True, "result": {"attributeIds": [
                {"attributeId": {"guid": f"20000000-0000-4000-8000-{index + 1:012d}"}}
                for index, _ in enumerate(params.get("zoneCategoryDataArray") or [])]}}
        if name == "GetProjectInfoFields":
            return {"succeeded": True, "result": {"fields": PROJECT_INFO_FIELDS}}
        if name == "CreateProjectInfoFields":
            return {"succeeded": True, "result": {"fields": [
                {"projectInfoId": f"field_{index}", "projectInfoName": (item or {}).get("projectInfoName")}
                for index, item in enumerate(params.get("projectInfoFields") or [])]}}
        if name == "SetProjectInfoField":
            return {"succeeded": True, "result": {}}
        if name == "GetElementsByType" and params.get("elementType") == "Zone":
            return {"succeeded": True, "result": {"elements": ZONES}}
        if name == "CreateInteriorElevations":
            return {"succeeded": True, "result": {"elements": [
                {"elementId": {"guid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}},
                {"elementId": {"guid": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"}},
            ]}}
        if name in ("IFCFileOperation", "GetElementsByType", "GetQuantitiesOfElements",
                    "SetDetailsOfElements", "DeleteElements", "MoveElements",
                    "PublishPublisherSet", "CreateColumns", "CreateSlabs",
                    "SetInteriorElevationsDetails"):
            return {"succeeded": True, "result": {}}
        if name == "ExecuteAppCommand":
            return {"succeeded": True, "result": {}}
        return {"succeeded": False,
                "error": {"code": 0, "message": f"Add-On command not found: {name}"}}

    if command == "API.GetTypesOfElements":
        return {"succeeded": True, "result": {"typesOfElements": [
            {"type": {"type": "Wall"}}, {"type": {"type": "Slab"}}]}}

    return {"succeeded": False, "error": {"code": 1, "message": f"Unknown command {command}"}}


class FakeArchicad:
    def __init__(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self):
        CALLS.clear()
        self.thread.start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/"
