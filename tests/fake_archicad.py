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
        if name == "GetProjectInfo":
            return {"succeeded": True, "result": {"projectName": "Test House",
                                                  "projectPath": "C:/models/test.pln"}}
        if name == "GetAllElements":
            return {"succeeded": True, "result": {"elements": ELEMENTS}}
        if name == "GetSelectedElements":
            return {"succeeded": True, "result": {"elements": []}}
        if name == "GetStories":
            return {"succeeded": True, "result": {"firstStory": 0, "lastStory": 2, "actStory": 0}}
        if name == "GetDetailsOfElements":
            return {"succeeded": True, "result": {"elements": DETAILS}}
        if name == "CreateWalls":
            return {"succeeded": True, "result": {
                "createdElements": [{"elementId": {"guid": "33333333-3333-4333-8333-333333333333"}}]}}
        if name == "GetLayoutSettings":
            return {"succeeded": True, "result": {"layoutSettings": [
                {"layoutName": "Лист 1", "horizontalSize": 420, "verticalSize": 297,
                 "leftMargin": 20, "rightMargin": 5, "topMargin": 5, "bottomMargin": 5},
                {"layoutName": "Лист 2", "horizontalSize": 400, "verticalSize": 300,
                 "leftMargin": 10, "rightMargin": 10, "topMargin": 10, "bottomMargin": 10},
            ]}}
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
