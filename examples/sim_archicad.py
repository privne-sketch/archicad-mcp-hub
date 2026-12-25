#!/usr/bin/env python3
"""A semantic stand-in for Archicad, used by examples/build_wall_simulation.py.

The point of this fake is that it validates what a command *means*, not just that its
JSON parses. Creating a composite with a skin whose building material does not exist
fails here, exactly as it would fail in Archicad. That is what makes the simulation
worth running: a wrong payload is caught before anyone tries it on a real project.

It implements the subset of the JSON API and Tapir commands the wall scenario needs:
attribute lookups, building materials, composites, walls, element details and quantities.

    python -m examples.sim_archicad            # start on a free port and print it
"""

from __future__ import annotations

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

# --------------------------------------------------------------------------- #
# Reference data an agent has to look up instead of inventing
# --------------------------------------------------------------------------- #
FILLS = [
    {"attributeId": {"guid": "fill-0001"}, "index": 1, "name": "Uniform Fill"},
    {"attributeId": {"guid": "fill-0002"}, "index": 2, "name": "Hatch 45°"},
    {"attributeId": {"guid": "fill-0003"}, "index": 3, "name": "Dotted"},
]
SURFACES = [
    {"attributeId": {"guid": "surf-0001"}, "index": 1, "name": "Plaster - white"},
    {"attributeId": {"guid": "surf-0002"}, "index": 2, "name": "Brick - red"},
    {"attributeId": {"guid": "surf-0003"}, "index": 3, "name": "Mineral wool"},
    {"attributeId": {"guid": "surf-0004"}, "index": 4, "name": "Plaster - facade"},
]
LINE_TYPES = [
    {"attributeId": {"guid": "line-0001"}, "index": 1, "name": "Solid Line"},
    {"attributeId": {"guid": "line-0002"}, "index": 2, "name": "Dashed Line"},
]


def _polygon_area(points: list[dict]) -> float:
    """Shoelace formula, in square metres."""
    total = 0.0
    count = len(points)
    for index in range(count):
        x1, y1 = points[index]["x"], points[index]["y"]
        x2, y2 = points[(index + 1) % count]["x"], points[(index + 1) % count]["y"]
        total += x1 * y2 - x2 * y1
    return total / 2.0


class SimError(RuntimeError):
    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.message = message
        self.code = code


class SimArchicad:
    """In-memory Archicad: stores what was created and checks every write."""

    def __init__(self):
        self.building_materials: dict[str, dict] = {}
        self.composites: dict[str, dict] = {}
        self.walls: list[dict] = []
        self.slabs: list[dict] = []
        self.beams: list[dict] = []
        self.zones: list[dict] = []
        self.calls: list[dict] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def _handler(self):
        sim = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # noqa: B007 - signature is fixed by the stdlib
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length) or b"{}")
                sim.calls.append(payload)
                try:
                    body = {"succeeded": True, "result": sim.dispatch(payload)}
                except SimError as exc:
                    body = {"succeeded": False,
                            "error": {"code": exc.code, "message": exc.message}}
                raw = json.dumps(body).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        return Handler

    # -- lifecycle ------------------------------------------------------
    def start(self) -> SimArchicad:
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    # -- dispatch -------------------------------------------------------
    def dispatch(self, payload: dict) -> Any:
        command = payload.get("command")
        params = payload.get("parameters") or {}

        if command == "API.IsAlive":
            return {"isAlive": True}
        if command == "API.GetProductInfo":
            return {"version": 30, "buildNumber": 3001, "languageCode": "INT"}

        if command == "API.GetFillAttributes":
            return {"attributes": FILLS, "attributeIds": [{"attributeId": f["attributeId"]} for f in FILLS]}
        if command == "API.GetSurfaceAttributes":
            return {"attributes": SURFACES}
        if command == "API.GetLineAttributes":
            return {"attributes": LINE_TYPES}

        if command == "API.ExecuteAddOnCommand":
            name = (params.get("addOnCommandId") or {}).get("commandName", "")
            return self.tapir(name, params.get("addOnCommandParameters") or {})

        raise SimError(f"Unknown command {command}", code=2)

    def tapir(self, name: str, p: dict) -> Any:
        if name == "GetProjectInfo":
            return {"projectName": "Demo - axis A wall", "projectPath": "C:/demo/wall.pln"}

        if name == "CreateBuildingMaterials":
            return self.create_building_materials(p)

        if name == "CreateComposites":
            return self.create_composites(p)

        if name == "CreateWalls":
            return self.create_walls(p)

        if name == "GetDetailsOfElements":
            return self.details(p)

        if name == "GetQuantitiesOfElements":
            return self.quantities(p)

        if name == "CreateSlabs":
            return self.create_slabs(p)

        if name == "CreateBeams":
            return self.create_beams(p)

        if name == "CreateZones":
            return self.create_zones(p)

        if name == "GetElementsByType":
            wanted = p.get("elementType")
            pools = {"Wall": self.walls, "Slab": self.slabs, "Beam": self.beams,
                     "Zone": self.zones}
            pool = self.walls + self.slabs + self.beams + self.zones if not wanted else pools.get(wanted, [])
            return {"elements": [{"elementId": {"guid": e["guid"]}} for e in pool]}

        if name == "GetAllElements":
            everything = self.walls + self.slabs + self.beams + self.zones
            return {"elements": [{"elementId": {"guid": e["guid"]}} for e in everything]}

        raise SimError(f"Add-On command not found: {name}", code=3)

    # -- commands with real validation ----------------------------------
    def create_building_materials(self, p: dict) -> dict:
        items = p.get("buildingMaterialDataArray") or []
        if not items:
            raise SimError("buildingMaterialDataArray must not be empty")
        overwrite = bool(p.get("overwriteExisting"))
        created = []
        for item in items:
            name = (item.get("name") or "").strip()
            if not name:
                raise SimError("Building Material name must not be empty")
            existing = next((bm for bm in self.building_materials.values()
                             if bm["name"].lower() == name.lower()), None)
            if existing and not overwrite:
                raise SimError(f"Building Material '{name}' already exists. "
                               "Set overwriteExisting to true to replace it.")
            guid = existing["attributeId"]["guid"] if existing else str(uuid.uuid4())
            record = {
                "attributeId": {"guid": guid},
                "name": name,
                "id": item.get("id") or name[:8],
                "manufacturer": item.get("manufacturer"),
                "description": item.get("description"),
                "cutFillIndex": item.get("cutFillIndex"),
                "cutFillPen": item.get("cutFillPen"),
                "cutSurfaceIndex": item.get("cutSurfaceIndex"),
                "thermalConductivity": item.get("thermalConductivity"),
                "density": item.get("density"),
            }
            self.building_materials[guid] = record
            created.append({"attributeId": {"guid": guid}})
        return {"attributeIds": created}

    def create_composites(self, p: dict) -> dict:
        items = p.get("compositeDataArray") or []
        if not items:
            raise SimError("compositeDataArray must not be empty")
        overwrite = bool(p.get("overwriteExisting"))
        created = []
        for item in items:
            name = (item.get("name") or "").strip()
            if not name:
                raise SimError("Composite name must not be empty")
            skins = item.get("skins") or []
            separators = item.get("separators") or []
            if not skins:
                raise SimError(f"Composite '{name}' has no skins")
            if len(separators) != len(skins) + 1:
                raise SimError(
                    f"Composite '{name}': {len(skins)} skins need {len(skins) + 1} "
                    f"separators, got {len(separators)}"
                )
            resolved = []
            for skin in skins:
                guid = ((skin.get("buildingMaterialId") or {}).get("attributeId") or {}).get("guid")
                material = self.building_materials.get(guid)
                if material is None:
                    raise SimError(
                        f"Composite '{name}': skin refers to an unknown Building Material "
                        f"'{guid}'. Create it first."
                    )
                thickness = skin.get("thickness")
                if not isinstance(thickness, (int, float)) or thickness <= 0:
                    raise SimError(f"Composite '{name}': skin thickness must be positive")
                resolved.append({"material": material["name"], "thickness": float(thickness),
                                 "type": skin.get("type")})

            existing = next((c for c in self.composites.values()
                             if c["name"].lower() == name.lower()), None)
            if existing and not overwrite:
                raise SimError(f"Composite '{name}' already exists. "
                               "Set overwriteExisting to true to replace it.")
            guid = existing["attributeId"]["guid"] if existing else str(uuid.uuid4())
            total = sum(s["thickness"] for s in resolved)
            self.composites[guid] = {
                "attributeId": {"guid": guid},
                "name": name,
                "useWith": item.get("useWith") or ["Wall"],
                "skins": resolved,
                "separators": len(separators),
                "totalThickness": round(total, 6),
            }
            created.append({"attributeId": {"guid": guid}})
        return {"attributeIds": created}

    def create_walls(self, p: dict) -> dict:
        walls = p.get("wallsData") or []
        if not walls:
            raise SimError("wallsData must not be empty")
        created = []
        for item in walls:
            beg, end = item.get("begCoordinate"), item.get("endCoordinate")
            if not beg or not end:
                raise SimError("Wall needs begCoordinate and endCoordinate")
            structure = item.get("structureType", "Basic")
            composite = None
            if structure == "Composite":
                guid = ((item.get("compositeId") or {}).get("attributeId") or {}).get("guid")
                composite = self.composites.get(guid)
                if composite is None:
                    raise SimError(
                        f"structureType is Composite but compositeId '{guid}' is unknown. "
                        "Create the composite first."
                    )
            length = ((end["x"] - beg["x"]) ** 2 + (end["y"] - beg["y"]) ** 2) ** 0.5
            if length <= 0:
                raise SimError("Wall length must be positive")
            guid = str(uuid.uuid4())
            self.walls.append({
                "guid": guid,
                "beg": beg, "end": end,
                "height": item.get("height", 3.0),
                "structureType": structure,
                "composite": composite["name"] if composite else None,
                "compositeGuid": composite["attributeId"]["guid"] if composite else None,
                "referenceLineLocation": item.get("referenceLineLocation", "Center"),
                "floorIndex": item.get("floorIndex", 0),
                "length": round(length, 6),
                "thickness": composite["totalThickness"] if composite else item.get("thickness"),
            })
            created.append({"elementId": {"guid": guid}})
        return {"createdElements": created}

    def details(self, p: dict) -> dict:
        """Everything the element knows, under the names the real API uses."""
        wanted = {(e.get("elementId") or {}).get("guid") for e in p.get("elements") or []}
        out = []
        for kind, pool in (("Wall", self.walls), ("Slab", self.slabs),
                           ("Beam", self.beams), ("Zone", self.zones)):
            for element in pool:
                if wanted and element["guid"] not in wanted:
                    continue
                data = {"elementId": {"guid": element["guid"]}, "type": kind,
                        "floorIndex": element.get("floorIndex", 0), "layerIndex": 1}
                data.update({k: v for k, v in element.items() if k != "guid"})
                if kind == "Wall":
                    data.setdefault("begCoordinate", element.get("beg"))
                    data.setdefault("endCoordinate", element.get("end"))
                    data.setdefault("compositeName", element.get("composite"))
                out.append({"success": True, "data": data})
        return {"elements": out}

    def quantities(self, p: dict) -> dict:
        wanted = {(e.get("elementId") or {}).get("guid") for e in p.get("elements") or []}
        out = []
        for wall in self.walls:
            if wanted and wall["guid"] not in wanted:
                continue
            thickness = wall.get("thickness") or 0.0
            out.append({"success": True, "data": {
                "type": "Wall", "length": wall["length"],
                "surface": round(wall["length"] * wall["height"], 6),
                "volume": round(wall["length"] * wall["height"] * thickness, 6)}})
        for slab in self.slabs:
            if wanted and slab["guid"] not in wanted:
                continue
            out.append({"success": True, "data": {
                "type": "Slab", "length": 0.0,
                "surface": round(slab["area"], 6),
                "volume": round(slab["area"] * slab["thickness"], 6)}})
        for beam in self.beams:
            if wanted and beam["guid"] not in wanted:
                continue
            out.append({"success": True, "data": {
                "type": "Beam", "length": round(beam["length"], 6),
                "surface": round(beam["length"] * beam["height"], 6),
                "volume": round(beam["length"] * beam["width"] * beam["height"], 6)}})
        for zone in self.zones:
            if wanted and zone["guid"] not in wanted:
                continue
            out.append({"success": True, "data": {
                "type": "Zone", "length": 0.0,
                "surface": round(zone["area"], 6), "volume": 0.0}})
        return {"elements": out}

    # -- slabs, beams, zones -------------------------------------------
    def create_slabs(self, p: dict) -> dict:
        items = p.get("slabsData") or []
        if not items:
            raise SimError("slabsData must not be empty")
        created = []
        for item in items:
            polygon = item.get("polygonCoordinates") or []
            if len(polygon) < 3:
                raise SimError("Slab needs at least three polygon points")
            level = item.get("level")
            if level is None:
                raise SimError("Slab needs a level")
            composite = None
            if item.get("compositeId"):
                guid = (item["compositeId"].get("attributeId") or {}).get("guid")
                composite = self.composites.get(guid)
                if composite is None:
                    raise SimError(f"Slab refers to unknown composite '{guid}'")
            thickness = item.get("thickness") or (composite["totalThickness"] if composite else None)
            if not thickness:
                raise SimError("Slab needs thickness or a composite that defines it")
            area = abs(_polygon_area(polygon))
            guid = str(uuid.uuid4())
            self.slabs.append({"guid": guid, "level": level, "area": area,
                               "thickness": float(thickness), "composite": composite["name"] if composite else None})
            created.append({"elementId": {"guid": guid}})
        return {"createdElements": created}

    def create_beams(self, p: dict) -> dict:
        items = p.get("beamsData") or []
        if not items:
            raise SimError("beamsData must not be empty")
        created = []
        for item in items:
            beg, end = item.get("begCoordinate"), item.get("endCoordinate")
            if not beg or not end or item.get("zCoordinate") is None:
                raise SimError("Beam needs begCoordinate, endCoordinate and zCoordinate")
            length = ((end["x"] - beg["x"]) ** 2 + (end["y"] - beg["y"]) ** 2) ** 0.5
            if length <= 0:
                raise SimError("Beam length must be positive")
            width = item.get("width")
            height = item.get("height")
            if not width or not height:
                raise SimError("Beam needs width and height")
            guid = str(uuid.uuid4())
            self.beams.append({"guid": guid, "length": length, "width": float(width),
                               "height": float(height), "z": item["zCoordinate"]})
            created.append({"elementId": {"guid": guid}})
        return {"createdElements": created}

    def create_zones(self, p: dict) -> dict:
        items = p.get("zonesData") or []
        if not items:
            raise SimError("zonesData must not be empty")
        created = []
        for item in items:
            name = (item.get("name") or "").strip()
            number = (item.get("numberStr") or "").strip()
            if not name or not number:
                raise SimError("Zone needs name and numberStr")
            geometry = item.get("geometry") or {}
            polygon = geometry.get("polygonCoordinates")
            if not polygon:
                raise SimError(f"Zone '{name}': manual geometry needs polygonCoordinates")
            if len(polygon) < 3:
                raise SimError(f"Zone '{name}': polygon needs at least three points")
            area = abs(_polygon_area(polygon))
            guid = str(uuid.uuid4())
            self.zones.append({"guid": guid, "name": name, "numberStr": number,
                               "area": area, "height": item.get("height"),
                               "polygon": polygon})
            created.append({"elementId": {"guid": guid}})
        return {"createdElements": created}
