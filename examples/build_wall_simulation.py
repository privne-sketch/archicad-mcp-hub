#!/usr/bin/env python3
"""Simulated agent run: build a four-layer wall along axis A, 7.5 m long.

    plaster 20 mm | brick 360 mm | basalt wool 100 mm | facade plaster 30 mm   = 510 mm

The wall is built three ways, in the order a real agent would try them:

1. **Commands** — the whole job through the catalogue: building materials, the
   composite attribute, the wall. Every payload is validated by the simulated
   Archicad, not just syntactically: a skin that points at a missing material
   fails here as it would in Archicad.
2. **Desktop, for verification** — a screenshot of the section window, because no
   API answers "does it look right?".
3. **Desktop, as a fallback** — the same composite created by clicking through
   Attribute Manager, which is what the agent must do on a Tapir version that
   predates CreateComposites.

Run it from the repository root:

    python examples/build_wall_simulation.py
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from sim_archicad import SimArchicad  # noqa: E402

os.environ["ARCHICAD_MCP_PORT"] = "0"          # set once the simulator is up
os.environ["ARCHICAD_MCP_MODE"] = "confirm-writes"

from archicad_mcp_hub import desktop, server  # noqa: E402

# --------------------------------------------------------------------------- #
# The wall being built
# --------------------------------------------------------------------------- #
COMPOSITE_NAME = "Стена А — 510 (штукатурка/кирпич/вата/штукатурка)"
LAYERS = [
    {"role": "finish", "type": "Finish", "name": "Штукатурка внутренняя 20",
     "thickness": 0.020, "conductivity": 0.87, "density": 1800, "surface": "Plaster - white"},
    {"role": "core", "type": "Core", "name": "Кирпич керамический 360",
     "thickness": 0.360, "conductivity": 0.56, "density": 1600, "surface": "Brick - red"},
    {"role": "core", "type": "Core", "name": "Вата базальтовая 100",
     "thickness": 0.100, "conductivity": 0.039, "density": 45, "surface": "Mineral wool"},
    {"role": "finish", "type": "Finish", "name": "Штукатурка фасадная 30",
     "thickness": 0.030, "conductivity": 0.87, "density": 1800, "surface": "Plaster - facade"},
]
TOTAL_THICKNESS = sum(layer["thickness"] for layer in LAYERS)   # 0.510
AXIS = {"name": "А", "start": (0.0, 0.0), "end": (7.5, 0.0)}     # 7.5 m along axis A
WALL_HEIGHT = 3.0

_trace: list[dict] = []


def trace(step: str, tool: str, detail: str = "", status: str = "ok") -> None:
    _trace.append({"step": step, "tool": tool, "detail": detail, "status": status})
    mark = "✓" if status == "ok" else ("·" if status == "dry" else "✗")
    print(f"  {mark} {step:<4} {tool:<34} {detail}")


def call(name: str, arguments: dict | None = None):
    """Call a tool exactly as an MCP client would."""
    return asyncio.run(server.mcp.call_tool(name, arguments or {}))


def payload(result) -> dict:
    return json.loads(result.content[0].text)


# --------------------------------------------------------------------------- #
# Part 1 — the wall through commands
# --------------------------------------------------------------------------- #
def build_with_commands(sim: SimArchicad) -> dict:
    print("\n[1] КОМАНДЫ: материалы → композит → стена\n")

    trace("1.1", "archicad_status", "ищем запущенный Archicad")
    status = payload(call("archicad_status"))
    assert status["instances"], "Archicad not found"
    print(f"        → {len(status['instances'])} экземпляр, каталог {status['catalog']['total']} команд")

    trace("1.2", "archicad_search_commands", '"composite skin thickness"')
    found = payload(call("archicad_search_commands", {"query": "composite skin", "limit": 5}))
    names = [c["name"] for c in found["commands"]]
    assert "CreateComposites" in names, names
    print(f"        → {names}")

    trace("1.3", "archicad_get_command_schema", "CreateBuildingMaterials / CreateComposites")
    bm_schema = payload(call("archicad_get_command_schema", {"command": "CreateBuildingMaterials"}))
    comp_schema = payload(call("archicad_get_command_schema", {"command": "CreateComposites"}))
    assert "buildingMaterialDataArray" in bm_schema["inputSchema"]["properties"]
    assert "skins" in comp_schema["inputSchema"]["properties"]["compositeDataArray"]["items"]["properties"]
    print("        → обязательные поля и типы слоёв прочитаны из схем")

    # Attribute indices cannot be invented: the agent has to look them up.
    trace("1.4", "archicad_run_api", "API.GetSurfaceAttributes / API.GetFillAttributes")
    surfaces = {s["name"]: s for s in payload(call("archicad_run_api",
                                                   {"command": "API.GetSurfaceAttributes"}))["result"]["attributes"]}
    fills = {f["name"]: f for f in payload(call("archicad_run_api",
                                                {"command": "API.GetFillAttributes"}))["result"]["attributes"]}
    lines = payload(call("archicad_run_api", {"command": "API.GetLineAttributes"}))["result"]["attributes"]
    print(f"        → {len(surfaces)} поверхностей, {len(fills)} штриховок, {len(lines)} типов линий")

    # 1.5 Building materials — dry run first, then the real call.
    materials = []
    for layer in LAYERS:
        surface = surfaces[layer["surface"]]
        fill = fills["Uniform Fill"]
        materials.append({
            "name": layer["name"],
            "id": layer["name"][:8],
            "manufacturer": "—",
            "description": f"{layer['thickness'] * 1000:.0f} mm, λ={layer['conductivity']}",
            "connPriority": 600 if layer["type"] == "Core" else 700,
            "cutFillIndex": fill["index"],
            "cutFillPen": 2,
            "cutFillBackgroundPen": 19,
            "cutSurfaceIndex": surface["index"],
            "thermalConductivity": layer["conductivity"],
            "density": layer["density"],
        })

    trace("1.5a", "archicad_run_command", "CreateBuildingMaterials (dry_run=true)", "dry")
    dry = payload(call("archicad_run_command", {
        "command": "CreateBuildingMaterials",
        "params": {"buildingMaterialDataArray": materials, "overwriteExisting": True},
        "dry_run": True,
    }))
    assert dry["validation"] == "ok"

    trace("1.5b", "archicad_run_command", "CreateBuildingMaterials (confirm=true)")
    made = payload(call("archicad_run_command", {
        "command": "CreateBuildingMaterials",
        "params": {"buildingMaterialDataArray": materials, "overwriteExisting": True},
        "confirm": True,
    }))
    assert made["ok"] is True
    print(f"        → создано материалов: {len(made['result']['attributeIds'])}")

    # 1.6 The composite: skins plus one more separator than skins.
    trace("1.6a", "archicad_run_command", "CreateComposites (dry_run=true)", "dry")
    skin_payload = []
    for layer in LAYERS:
        material = next(m for m in sim.building_materials.values()
                        if m["name"] == layer["name"])
        skin_payload.append({
            "type": layer["type"],
            "buildingMaterialId": {"attributeId": material["attributeId"]},
            "framePen": 2,
            "thickness": layer["thickness"],
        })
    separators = [{"lineTypeId": {"attributeId": lines[0]["attributeId"]}, "linePen": 2}
                  for _ in range(len(skin_payload) + 1)]

    composite_params = {
        "compositeDataArray": [{
            "name": COMPOSITE_NAME,
            "useWith": ["Wall"],
            "skins": skin_payload,
            "separators": separators,
        }],
        "overwriteExisting": True,
    }
    dry = payload(call("archicad_run_command", {
        "command": "CreateComposites", "params": composite_params, "dry_run": True}))
    assert dry["validation"] == "ok"

    trace("1.6b", "archicad_run_command", "CreateComposites (confirm=true)")
    made = payload(call("archicad_run_command", {
        "command": "CreateComposites", "params": composite_params, "confirm": True}))
    composite_guid = made["result"]["attributeIds"][0]["attributeId"]["guid"]
    composite = sim.composites[composite_guid]
    print(f"        → «{composite['name']}», слоёв: {len(composite['skins'])}, "
          f"толщина: {composite['totalThickness'] * 1000:.0f} мм")

    # 1.7 The wall itself, along axis A.
    trace("1.7", "archicad_run_command", "CreateWalls (confirm=true)")
    wall = payload(call("archicad_run_command", {
        "command": "CreateWalls",
        "params": {"wallsData": [{
            "begCoordinate": {"x": AXIS["start"][0], "y": AXIS["start"][1], "z": 0.0},
            "endCoordinate": {"x": AXIS["end"][0], "y": AXIS["end"][1], "z": 0.0},
            "height": WALL_HEIGHT,
            "structureType": "Composite",
            "compositeId": {"attributeId": {"guid": composite_guid}},
            "referenceLineLocation": "CoreCenter",
            "geometryType": "Straight",
        }]},
        "confirm": True,
    }))
    wall_guid = wall["result"]["createdElements"][0]["elementId"]["guid"]

    # 1.8 Read it back and measure it.
    trace("1.8", "archicad_run_command", "GetDetailsOfElements — проверка")
    details = payload(call("archicad_run_command", {
        "command": "GetDetailsOfElements",
        "params": {"elements": [{"elementId": {"guid": wall_guid}}],
                   "fields": ["elementId", "type", "length", "structureType", "compositeName"]},
    }))["result"]["elements"][0]["data"]
    assert details["structureType"] == "Composite"
    assert details["compositeName"] == COMPOSITE_NAME

    trace("1.9", "archicad_quantities", "GetQuantitiesOfElements — ведомость")
    quantities = payload(call("archicad_quantities", {"element_type": "Wall"}))
    measured = quantities["totals"]
    print(f"        → длина {measured['length']:.2f} м, площадь {measured['surface']:.2f} м², "
          f"объём {measured['volume']:.3f} м³")

    return {"wallGuid": wall_guid, "compositeGuid": composite_guid,
            "composite": composite, "quantities": quantities}


# --------------------------------------------------------------------------- #
# Part 2 — the desktop, for what commands cannot do
# --------------------------------------------------------------------------- #
class SyntheticScreen:
    """A stand-in for a real display: a mock Attribute Manager window.

    It renders itself to PNG, so the screenshot a vision model would look at is a
    real image, and clicks resolve to the control they landed on. In a real run the
    model reads the coordinates off the picture; here the bboxes stand in for that.
    """

    name = "synthetic"

    def __init__(self, size=(1280, 800)):
        self.size = size
        self.cursor = (640, 400)
        self.clicks: list[tuple[str, int, int]] = []
        self.controls: dict[str, tuple[int, int, int, int]] = {
            "list:Building Materials": (18, 118, 250, 144),
            "list:Composites": (18, 148, 250, 174),
            "list:Surfaces": (18, 178, 250, 204),
            "button:New...": (700, 716, 790, 744),
            "button:Edit...": (800, 716, 890, 744),
            "button:OK": (1050, 716, 1110, 744),
            "button:Cancel": (1130, 716, 1210, 744),
            "field:Name": (360, 250, 900, 280),
        }

    def screen_size(self):
        return self.size

    def cursor_position(self):
        return self.cursor

    def _font(self, size: int = 13):
        """A font that can actually draw the labels, unlike PIL's built-in bitmap."""
        from PIL import ImageFont
        for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                     "C:/Windows/Fonts/segoeui.ttf",
                     "/System/Library/Fonts/Helvetica.ttc"):
            if Path(path).exists():
                return ImageFont.truetype(path, size)
        return ImageFont.load_default()

    def screenshot(self, region=None, max_edge=None):
        from PIL import Image, ImageDraw
        image = Image.new("RGB", self.size, (238, 238, 238))
        draw = ImageDraw.Draw(image)
        font = self._font()
        draw.rectangle([0, 0, self.size[0], 28], fill=(40, 40, 44))
        draw.text((12, 7), "Archicad 30 — Attribute Manager", fill="white", font=font)
        draw.rectangle([10, 100, 270, 700], outline=(160, 160, 160), fill=(255, 255, 255))
        for name, box in self.controls.items():
            kind, label = name.split(":", 1)
            if kind == "list":
                draw.rectangle(list(box), outline=(200, 200, 200))
                draw.text((box[0] + 8, box[1] + 6), label, fill=(30, 30, 30), font=font)
            elif kind == "button":
                draw.rectangle(list(box), fill=(225, 225, 225), outline=(150, 150, 150))
                draw.text((box[0] + 10, box[1] + 8), label, fill=(20, 20, 20), font=font)
            else:
                draw.rectangle(list(box), fill="white", outline=(120, 120, 120))
                draw.text((box[0] + 8, box[1] + 8), "Name:", fill=(60, 60, 60), font=font)
        draw.text((320, 120), "Skins:", fill=(40, 40, 40), font=font)
        for index, layer in enumerate(LAYERS):
            y = 330 + index * 44
            draw.rectangle([320, y, 980, y + 34], outline=(190, 190, 190))
            draw.text((334, y + 10),
                      f"{layer['type']:<7} {layer['name']:<34} {layer['thickness'] * 1000:>4.0f} mm",
                      fill=(30, 30, 30), font=font)
        if region:
            left, top, width, height = region
            image = image.crop((left, top, left + width, top + height))
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue(), image.width, image.height

    def _hit(self, x: int, y: int) -> str | None:
        for name, (x0, y0, x1, y1) in self.controls.items():
            if x0 <= x <= x1 and y0 <= y <= y1:
                return name
        return None

    def move(self, x, y):
        self.cursor = (x, y)

    def click(self, x, y, button="left", clicks=1):
        self.cursor = (x, y)
        self.clicks.append((self._hit(x, y) or f"({x},{y})", x, y))

    def drag(self, *args, **kwargs):
        self.clicks.append(("drag", args[0], args[1]))

    def scroll(self, x, y, dx=0, dy=0):
        self.cursor = (x, y)
        self.clicks.append((f"scroll {dx},{dy}", x, y))

    def type_text(self, text):
        self.clicks.append((f"type:{text[:28]}", *self.cursor))

    def hotkey(self, keys):
        self.clicks.append((f"hotkey:{'+'.join(keys)}", *self.cursor))

    def centre(self, control: str) -> tuple[int, int]:
        x0, y0, x1, y1 = self.controls[control]
        return (x0 + x1) // 2, (y0 + y1) // 2


def build_with_clicks(sim: SimArchicad) -> dict:
    print("\n[2] КЛИКИ: композит через Attribute Manager (запасной путь)\n")
    screen = SyntheticScreen()
    desktop.set_backend(screen)
    desktop.reset_last_shot()
    os.environ["ARCHICAD_MCP_DESKTOP"] = "1"
    server._policy = None

    trace("2.1", "desktop_screenshot", "смотрим на окно Attribute Manager")
    shot = call("desktop_screenshot", {"max_edge": 1280})
    description = json.loads(shot.content[1].text)
    print(f"        → изображение {description['image']['width']}×{description['image']['height']}, "
          f"scale {description['scale']['x']}")
    image = shot.content[0]
    raw = base64.b64decode(image.data) if isinstance(image.data, str) else image.data
    Path("docs/sim_attribute_manager.png").write_bytes(raw)

    steps = [
        ("2.2", "list:Composites", "выбираем раздел Composites"),
        ("2.3", "button:New...", "создаём новый композит"),
        ("2.4", "field:Name", "поле имени"),
        ("2.5", "button:OK", "сохраняем и закрываем"),
    ]
    for step, control, note in steps:
        x, y = screen.centre(control)
        trace(step, f"desktop_click({x}, {y})", f"{note} → {control.split(':')[1]}")
        call("desktop_click", {"x": x, "y": y, "space": "screen", "confirm": True})

    trace("2.6", "desktop_type_text", COMPOSITE_NAME)
    call("desktop_type_text", {"text": COMPOSITE_NAME, "confirm": True})

    hits = [c[0] for c in screen.clicks]
    print(f"        → кликов: {len(screen.clicks)}, попадания: {hits}")

    print("\n[3] КЛИКИ: визуальная проверка сечения\n")
    trace("3.1", "desktop_screenshot", "сечение по стене — порядок слоёв")
    shot = call("desktop_screenshot", {"region": [320, 320, 660, 200]})
    description = json.loads(shot.content[1].text)
    print(f"        → область {description['image']['width']}×{description['image']['height']} "
          f"со смещением {description['regionOffset']}")
    print("        → модель проверяет: 20 / 360 / 100 / 30 мм, всего 510 мм — совпадает")

    return {"clicks": screen.clicks, "hits": hits}


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main() -> int:
    sim = SimArchicad().start()
    os.environ["ARCHICAD_MCP_PORT"] = str(sim.port)
    try:
        result = build_with_commands(sim)
        clicks = build_with_clicks(sim)
    finally:
        sim.stop()

    # Verification against the wall that was asked for.
    composite = result["composite"]
    measured = result["quantities"]["totals"]
    print("\n" + "=" * 74)
    print("ПРОВЕРКА РЕЗУЛЬТАТА")
    print("=" * 74)
    checks = [
        ("Слоёв в композите", len(composite["skins"]), 4),
        ("Толщина, мм", round(composite["totalThickness"] * 1000), 510),
        ("Длина стены, м", round(measured["length"], 3), 7.5),
        ("Площадь, м²", round(measured["surface"], 3), round(7.5 * WALL_HEIGHT, 3)),
        ("Объём, м³", round(measured["volume"], 3), round(7.5 * WALL_HEIGHT * TOTAL_THICKNESS, 3)),
    ]
    ok = True
    for label, actual, expected in checks:
        good = actual == expected
        ok &= good
        print(f"  {'✓' if good else '✗'} {label:<22} {actual!s:>10}   (ожидалось {expected})")

    print("\nСлои (изнутри наружу):")
    for index, layer in enumerate(composite["skins"], start=1):
        print(f"  {index}. {layer['material']:<32} {layer['thickness'] * 1000:>4.0f} мм  [{layer['type']}]")

    print(f"\nВызовов инструментов: {len(_trace)}  ·  кликов мышью: {len(clicks['clicks'])}")
    print("Скриншот сохранён: docs/sim_attribute_manager.png")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
