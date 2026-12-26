#!/usr/bin/env python3
"""Simulated agent run: an individual house, 20 x 10 m, from foundation to zones.

The request, as a user would phrase it:

    foundation slab 300 mm with a perimeter grade beam, insulated with EPS;
    three-layer panel walls (polished concrete / 150 mm basalt wool / 140 mm concrete);
    flat roof of hollow-core slabs, 200 mm EPS, screed to falls, two layers of
    torch-applied waterproofing; 700 mm concrete parapets carrying on the outer
    wall layer; living-kitchen in the middle under a 5 m ceiling; boiler room and
    laundry; partitions of plaster / 150 mm aerated concrete / plaster;
    master suite (bedroom, wardrobe, bathroom with bathtub) and three more bedrooms.

The agent does four things, in order:

1. **Plans** — lays out the rooms inside the rectangle and checks the areas add up.
2. **Builds the shell** — materials, composites, foundation, walls, roof, parapets.
3. **Builds the layout** — partitions and zones for every room.
4. **Verifies** — measures what it built and compares it with what was asked.

    python examples/build_house_simulation.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from sim_archicad import SimArchicad  # noqa: E402

os.environ["ARCHICAD_MCP_PORT"] = "0"
os.environ["ARCHICAD_MCP_MODE"] = "confirm-writes"

from archicad_mcp_hub import server  # noqa: E402

# --------------------------------------------------------------------------- #
# The brief, as numbers
# --------------------------------------------------------------------------- #
HOUSE_W, HOUSE_D = 20.0, 10.0          # rectangle from the brief
H_STD, H_HIGH = 3.0, 5.0               # ceiling heights: general and over the living room

EXT_T = 0.370                          # 140 concrete + 150 wool + 80 polished concrete
PART_T = 0.190                         # 20 plaster + 150 aerated concrete + 20 plaster
SLAB_T = 0.300                         # foundation slab
BEAM_W, BEAM_H = 0.400, 0.400          # perimeter grade beam
HOLLOW_SLAB_T = 0.220                  # hollow-core roof slabs
ROOF_T = 0.200 + 0.080 + 0.010         # EPS + screed to falls + two waterproofing layers
PARAPET_H, PARAPET_T = 0.700, 0.080    # carries on the outer wall layer

X0, X1 = EXT_T, HOUSE_W - EXT_T        # inside face of the exterior walls: 0.37 .. 19.63
Y0, Y1 = EXT_T, HOUSE_D - EXT_T        # 0.37 .. 9.63
LIV_X0, LIV_X1 = 7.0, 13.0             # the living-kitchen sits in the middle

# Rooms: name, number, rectangle, ceiling height, whether it is a wet room.
ROOMS = [
    ("Гостиная-кухня", "01", (LIV_X0, Y0, LIV_X1, Y1), H_HIGH, False),
    ("Холл запад", "02", (5.8, Y0, 7.0, Y1), H_STD, False),
    ("Холл восток", "03", (13.0, Y0, 14.2, Y1), H_STD, False),
    ("Спальня мастер", "04", (X0, 6.2, 5.8, Y1), H_STD, False),
    ("Гардероб", "05", (3.5, 3.4, 5.8, 6.2), H_STD, False),
    ("Санузел мастер", "06", (X0, 3.4, 3.5, 6.2), H_STD, True),
    ("Спальня 2", "07", (X0, Y0, 5.8, 3.4), H_STD, False),
    ("Спальня 3", "08", (14.2, 6.2, X1, Y1), H_STD, False),
    ("Спальня 4", "09", (14.2, 3.4, X1, 6.2), H_STD, False),
    ("Постирочная", "10", (14.2, 2.0, X1, 3.4), H_STD, True),
    ("Котельная", "11", (14.2, Y0, X1, 2.0), H_STD, True),
]

# Partitions: (x1, y1, x2, y2). Doors are not modelled in this pass.
PARTITIONS = [
    (5.8, Y0, 5.8, Y1),          # hall / left wing
    (X0, 6.2, 5.8, 6.2),         # master bedroom
    (X0, 3.4, 5.8, 3.4),         # bedroom 2
    (3.5, 3.4, 3.5, 6.2),        # bathroom | wardrobe
    (14.2, Y0, 14.2, Y1),        # hall / right wing
    (14.2, 6.2, X1, 6.2),        # bedroom 3
    (14.2, 3.4, X1, 3.4),        # bedroom 4
    (14.2, 2.0, X1, 2.0),        # laundry | boiler
]

# Exterior walls, split where the height changes: (x1, y1, x2, y2, height)
EXTERIOR = [
    (0, 0, LIV_X0, 0, H_STD), (LIV_X0, 0, LIV_X1, 0, H_HIGH), (LIV_X1, 0, HOUSE_W, 0, H_STD),
    (0, HOUSE_D, LIV_X0, HOUSE_D, H_STD), (LIV_X0, HOUSE_D, LIV_X1, HOUSE_D, H_HIGH),
    (LIV_X1, HOUSE_D, HOUSE_W, HOUSE_D, H_STD),
    (0, 0, 0, HOUSE_D, H_STD), (HOUSE_W, 0, HOUSE_W, HOUSE_D, H_STD),
]

MATERIALS = [
    {"name": "Бетон B25 W6", "id": "B25", "connPriority": 600, "thermalConductivity": 2.04, "density": 2500},
    {"name": "Вата базальтовая 150", "id": "WOOL150", "connPriority": 500, "thermalConductivity": 0.039, "density": 45},
    {"name": "Пенополистирол 200", "id": "EPS200", "connPriority": 500, "thermalConductivity": 0.038, "density": 30},
    {"name": "Пенополистирол 100", "id": "EPS100", "connPriority": 500, "thermalConductivity": 0.038, "density": 30},
    {"name": "Бетон полированный", "id": "POLISHED", "connPriority": 700, "thermalConductivity": 2.04, "density": 2500},
    {"name": "Газобетон 150", "id": "AAC150", "connPriority": 500, "thermalConductivity": 0.12, "density": 500},
    {"name": "Штукатурка 20", "id": "PLASTER20", "connPriority": 700, "thermalConductivity": 0.87, "density": 1800},
    {"name": "Стяжка ЦПС", "id": "SCREED", "connPriority": 700, "thermalConductivity": 0.93, "density": 2000},
    {"name": "Гидроизоляция наплавляемая", "id": "WPROOF", "connPriority": 700, "thermalConductivity": 0.17, "density": 1200},
    {"name": "Плита пустотная 220", "id": "HOLLOW220", "connPriority": 600, "thermalConductivity": 2.04, "density": 2500},
]

_trace: list[tuple[str, str, str]] = []


def trace(step: str, tool: str, detail: str = "") -> None:
    _trace.append((step, tool, detail))
    print(f"  ✓ {step:<5} {tool:<32} {detail}")


def call(name: str, arguments: dict | None = None):
    return asyncio.run(server.mcp.call_tool(name, arguments or {}))


def payload(result) -> dict:
    return json.loads(result.content[0].text)


def rect(x0, y0, x1, y1) -> list[dict]:
    return [{"x": x0, "y": y0}, {"x": x1, "y": y0}, {"x": x1, "y": y1}, {"x": x0, "y": y1}]


def area(box) -> float:
    x0, y0, x1, y1 = box
    return round((x1 - x0) * (y1 - y0), 4)


# --------------------------------------------------------------------------- #
# 1. Plan
# --------------------------------------------------------------------------- #
def plan() -> dict:
    print("\n[1] ПЛАНИРОВКА: делим 20 × 10 м на помещения\n")
    rows = []
    for name, number, box, height, wet in ROOMS:
        rows.append({"name": name, "number": number, "area": area(box), "height": height, "wet": wet})
    total = round(sum(r["area"] for r in rows), 2)
    inside = round((X1 - X0) * (Y1 - Y0), 2)
    print(f"  {'№':<3} {'Помещение':<20} {'Площадь':>8} {'Потолок':>8}")
    for row in rows:
        note = " · мокрое" if row["wet"] else ""
        print(f"  {row['number']:<3} {row['name']:<20} {row['area']:>7.1f} м² {row['height']:>6.1f} м{note}")
    print(f"\n  Итого по помещениям: {total:.2f} м²  ·  внутренняя площадь: {inside:.2f} м²")
    assert abs(total - inside) < 0.2, (total, inside)
    trace("1.1", "план", f"{len(rows)} помещений, {total:.1f} м², сходится с габаритом")
    return {"rooms": rows, "total": total, "inside": inside}


# --------------------------------------------------------------------------- #
# 2. Shell
# --------------------------------------------------------------------------- #
def build_shell(sim: SimArchicad) -> dict:
    print("\n[2] КОНСТРУКЦИИ: материалы → композиты → фундамент → стены → кровля\n")

    trace("2.1", "CreateBuildingMaterials", f"{len(MATERIALS)} материалов")
    made = payload(call("archicad_run_command", {
        "command": "CreateBuildingMaterials",
        "params": {"buildingMaterialDataArray": [
            {**m, "cutFillIndex": 1, "cutFillPen": 2, "cutSurfaceIndex": 1}
            for m in MATERIALS], "overwriteExisting": True},
        "confirm": True}))
    assert made["ok"]

    by_name = {m["name"]: m["attributeId"]["guid"] for m in sim.building_materials.values()}

    def skin(material: str, thickness: float, kind: str = "Core") -> dict:
        return {"type": kind, "buildingMaterialId": {"attributeId": {"guid": by_name[material]}},
                "framePen": 2, "thickness": thickness}

    composites = {
        "Наружная стена 370 (полир. бетон / вата / ж/б)": {
            "skins": [skin("Бетон полированный", 0.080, "Finish"),
                      skin("Вата базальтовая 150", 0.150),
                      skin("Бетон B25 W6", 0.140)],
            "useWith": ["Wall"]},
        "Перегородка 190 (штукатурка / газобетон / штукатурка)": {
            "skins": [skin("Штукатурка 20", 0.020, "Finish"),
                      skin("Газобетон 150", 0.150),
                      skin("Штукатурка 20", 0.020, "Finish")],
            "useWith": ["Wall"]},
        "Кровельный пирог 290 (ЭППС / стяжка / гидроизоляция)": {
            "skins": [skin("Пенополистирол 200", 0.200),
                      skin("Стяжка ЦПС", 0.080, "Finish"),
                      skin("Гидроизоляция наплавляемая", 0.010, "Finish")],
            "useWith": ["Roof", "Slab"]},
    }

    trace("2.2", "CreateComposites", f"{len(composites)} композита")
    separators = [{"lineTypeId": {"attributeId": {"guid": "line-0001"}}, "linePen": 2}]
    made = payload(call("archicad_run_command", {
        "command": "CreateComposites",
        "params": {"compositeDataArray": [
            {"name": name, "useWith": spec["useWith"], "skins": spec["skins"],
             "separators": separators * (len(spec["skins"]) + 1)}
            for name, spec in composites.items()],
            "overwriteExisting": True},
        "confirm": True}))
    assert made["ok"]
    comp_guid = {c["name"]: c["attributeId"]["guid"] for c in sim.composites.values()}

    # --- foundation: slab, grade beams, perimeter insulation -------------
    trace("2.3", "CreateSlabs", "плита 300 мм, 20 × 10 м")
    made = payload(call("archicad_run_command", {
        "command": "CreateSlabs",
        "params": {"slabsData": [{
            "level": -SLAB_T, "polygonCoordinates": rect(0, 0, HOUSE_W, HOUSE_D),
            "thickness": SLAB_T,
            "buildingMaterialId": {"attributeId": {"guid": by_name["Бетон B25 W6"]}},
            "structureType": "Basic"}]},
        "confirm": True}))
    assert made["ok"]

    beam_ring = [(0, 0, HOUSE_W, 0), (HOUSE_W, 0, HOUSE_W, HOUSE_D),
                 (HOUSE_W, HOUSE_D, 0, HOUSE_D), (0, HOUSE_D, 0, 0)]
    trace("2.4", "CreateBeams", "ростверк 400 × 400 по периметру")
    made = payload(call("archicad_run_command", {
        "command": "CreateBeams",
        "params": {"beamsData": [{
            "begCoordinate": {"x": a, "y": b, "z": 0}, "endCoordinate": {"x": c, "y": d, "z": 0},
            "zCoordinate": -BEAM_H, "width": BEAM_W, "height": BEAM_H,
            "buildingMaterialId": {"attributeId": {"guid": by_name["Бетон B25 W6"]}},
        } for a, b, c, d in beam_ring]},
        "confirm": True}))
    assert made["ok"]

    trace("2.5", "CreateWalls", "утепление цоколя ППС 100 мм по периметру")
    made = payload(call("archicad_run_command", {
        "command": "CreateWalls",
        "params": {"wallsData": [{
            "begCoordinate": {"x": a, "y": b, "z": 0}, "endCoordinate": {"x": c, "y": d, "z": 0},
            "height": 0.6, "thickness": 0.100, "structureType": "Basic",
            "floorIndex": -1,  # below the ground floor: not part of its plan
            "buildingMaterialId": {"attributeId": {"guid": by_name["Пенополистирол 100"]}},
        } for a, b, c, d in beam_ring]},
        "confirm": True}))
    assert made["ok"]

    # --- exterior walls ---------------------------------------------------
    trace("2.6", "CreateWalls", f"наружные стены 370 мм, {len(EXTERIOR)} сегментов")
    made = payload(call("archicad_run_command", {
        "command": "CreateWalls",
        "params": {"wallsData": [{
            "begCoordinate": {"x": a, "y": b, "z": 0}, "endCoordinate": {"x": c, "y": d, "z": 0},
            "height": h, "structureType": "Composite",
            "compositeId": {"attributeId": {"guid": comp_guid["Наружная стена 370 (полир. бетон / вата / ж/б)"]}},
            "referenceLineLocation": "CoreCenter", "geometryType": "Straight",
        } for a, b, c, d, h in EXTERIOR]},
        "confirm": True}))
    assert made["ok"]

    # --- roof: hollow-core slabs, then the build-up ----------------------
    trace("2.7", "CreateSlabs", "плиты пустотные 220 мм на отметках 3,00 и 5,00")
    roof_slabs = [
        {"level": H_STD, "polygonCoordinates": rect(X0, Y0, LIV_X0, Y1)},
        {"level": H_STD, "polygonCoordinates": rect(LIV_X1, Y0, X1, Y1)},
        {"level": H_HIGH, "polygonCoordinates": rect(LIV_X0, Y0, LIV_X1, Y1)},
    ]
    made = payload(call("archicad_run_command", {
        "command": "CreateSlabs",
        "params": {"slabsData": [
            {**s, "thickness": HOLLOW_SLAB_T,
             "buildingMaterialId": {"attributeId": {"guid": by_name["Плита пустотная 220"]}},
             "structureType": "Basic"} for s in roof_slabs]},
        "confirm": True}))
    assert made["ok"]

    trace("2.8", "CreateSlabs", "кровельный пирог 290 мм поверх плит")
    made = payload(call("archicad_run_command", {
        "command": "CreateSlabs",
        "params": {"slabsData": [
            {**s, "level": s["level"] + HOLLOW_SLAB_T,
             "compositeId": {"attributeId": {"guid": comp_guid["Кровельный пирог 290 (ЭППС / стяжка / гидроизоляция)"]}},
             "structureType": "Composite"} for s in roof_slabs]},
        "confirm": True}))
    assert made["ok"]

    trace("2.9", "CreateWalls", "парапеты 700 мм, продолжение наружного слоя")
    made = payload(call("archicad_run_command", {
        "command": "CreateWalls",
        "params": {"wallsData": [{
            "begCoordinate": {"x": a, "y": b, "z": 0}, "endCoordinate": {"x": c, "y": d, "z": 0},
            "height": PARAPET_H, "thickness": PARAPET_T, "structureType": "Basic",
            "floorIndex": 1,   # the roof storey: its own plan, not this one
            "buildingMaterialId": {"attributeId": {"guid": by_name["Бетон полированный"]}},
        } for a, b, c, d in beam_ring]},
        "confirm": True}))
    assert made["ok"]

    return {"materials": by_name, "composites": comp_guid}


# --------------------------------------------------------------------------- #
# 3. Layout
# --------------------------------------------------------------------------- #
def build_layout(sim: SimArchicad, guids: dict) -> None:
    print("\n[3] ПЛАНИРОВКА: перегородки и помещения\n")

    trace("3.1", "CreateWalls", f"перегородки 190 мм, {len(PARTITIONS)} сегментов")
    made = payload(call("archicad_run_command", {
        "command": "CreateWalls",
        "params": {"wallsData": [{
            "begCoordinate": {"x": a, "y": b, "z": 0}, "endCoordinate": {"x": c, "y": d, "z": 0},
            "height": H_STD, "structureType": "Composite",
            "compositeId": {"attributeId": {"guid": guids["composites"]["Перегородка 190 (штукатурка / газобетон / штукатурка)"]}},
            "referenceLineLocation": "Center", "geometryType": "Straight",
        } for a, b, c, d in PARTITIONS]},
        "confirm": True}))
    assert made["ok"]

    trace("3.2", "CreateZones", f"{len(ROOMS)} помещений с высотами")
    made = payload(call("archicad_run_command", {
        "command": "CreateZones",
        "params": {"zonesData": [{
            "name": name, "numberStr": number, "height": height,
            "geometry": {"polygonCoordinates": rect(*box)},
        } for name, number, box, height, _ in ROOMS]},
        "confirm": True}))
    assert made["ok"]
    print(f"        → помещений создано: {len(sim.zones)}")


# --------------------------------------------------------------------------- #
# 4. Verification
# --------------------------------------------------------------------------- #
def verify(sim: SimArchicad) -> bool:
    print("\n[4] ПРОВЕРКА: что получилось против того, что просили\n")

    def measure(pool) -> tuple[float, float, float]:
        length = surface = volume = 0.0
        for element in pool:
            if element in sim.walls:
                length += element["length"]
                surface += element["length"] * element["height"]
                volume += element["length"] * element["height"] * (element["thickness"] or 0)
            elif element in sim.slabs:
                surface += element["area"]
                volume += element["area"] * element["thickness"]
            elif element in sim.beams:
                length += element["length"]
                surface += element["length"] * element["height"]
                volume += element["length"] * element["width"] * element["height"]
        return round(length, 2), round(surface, 2), round(volume, 3)

    ext = [w for w in sim.walls if w["composite"] and "Наружная" in w["composite"]]
    parts = [w for w in sim.walls if w["composite"] and "Перегородка" in w["composite"]]
    parapets = [w for w in sim.walls if w["height"] == PARAPET_H]
    slabs = sim.slabs
    beams = sim.beams
    zones = sim.zones

    # Length of every segment, including the vertical ones where c == a.
    ext_area_expected = sum((((c - a) ** 2 + (d - b) ** 2) ** 0.5) * h
                            for a, b, c, d, h in EXTERIOR)
    checks = [
        ("Площадь дома (габарит)", round(HOUSE_W * HOUSE_D, 2), 200.0),
        ("Площадь помещений", round(sum(z["area"] for z in zones), 2), round((X1 - X0) * (Y1 - Y0), 2)),
        ("Помещений", len(zones), 11),
        ("Наружные стены, м²", round(measure(ext)[1], 2), round(ext_area_expected, 2)),
        ("Перегородки, м", round(measure(parts)[0], 2), 48.47),
        ("Плита фундамента, м³", round(measure([s for s in slabs if s["thickness"] == SLAB_T])[2], 3), 60.0),
        ("Ростверк, м³", round(measure(beams)[2], 3), 9.6),
        ("Плиты покрытия, м²", round(measure([s for s in slabs if s["thickness"] == HOLLOW_SLAB_T])[1], 2),
         round((X1 - X0) * (Y1 - Y0), 2)),
        ("Парапеты, м", round(measure(parapets)[0], 2), 60.0),
    ]

    ok = True
    print(f"  {'Показатель':<30} {'Факт':>10} {'Ожидалось':>12}")
    for label, actual, expected in checks:
        good = abs(actual - expected) <= max(0.05, abs(expected) * 0.005)
        ok &= good
        print(f"  {'✓' if good else '✗'} {label:<28} {actual:>10.2f} {expected:>12.2f}")

    print("\n  Высоты потолков:")
    heights = sorted({z["height"] for z in zones})
    print(f"    {heights}  ·  гостиная-кухня: "
          f"{[z['height'] for z in zones if 'Гостиная' in z['name']][0]} м")

    print("\n  Мокрые помещения:")
    for zone in zones:
        if zone["name"] in ("Санузел мастер", "Постирочная", "Котельная"):
            print(f"    · {zone['name']}: {zone['area']:.1f} м²")

    print("\n  Мастер-зона:")
    for zone in zones:
        if zone["name"] in ("Спальня мастер", "Гардероб", "Санузел мастер"):
            print(f"    · {zone['name']}: {zone['area']:.1f} м²")

    bedrooms = [z for z in zones if "Спальня" in z["name"]]
    print(f"\n  Спален: {len(bedrooms)} (мастер + {len(bedrooms) - 1})")

    return ok




# --------------------------------------------------------------------------- #
# Floor plan drawing
# --------------------------------------------------------------------------- #
SCALE = 45.0            # pixels per metre
OX, OY = 110.0, 150.0   # plan origin on the canvas
CANVAS_W, CANVAS_H = 1440, 780


def _px(x: float, y: float) -> tuple[float, float]:
    """Metres to pixels, with north at the top of the picture."""
    return OX + x * SCALE, OY + (HOUSE_D - y) * SCALE


def _room_fill(name: str, wet: bool) -> str:
    if wet:
        return "#dcecec"
    if "Гостиная" in name:
        return "#f6e7cf"
    if "Спальня" in name:
        return "#dfe8f3"
    if "Гардероб" in name:
        return "#ece4f2"
    return "#eeeeee"


def draw_plan(path: str = "docs/house_plan.svg") -> None:
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{CANVAS_W}" height="{CANVAS_H}" '
             f'viewBox="0 0 {CANVAS_W} {CANVAS_H}" font-family="DejaVu Sans, Segoe UI, sans-serif">']
    parts.append(f'<rect width="{CANVAS_W}" height="{CANVAS_H}" fill="#ffffff"/>')
    parts.append('<text x="40" y="46" font-size="24" font-weight="bold" fill="#1a1a1a">'
                 'Индивидуальный жилой дом · 20 × 10 м</text>')
    parts.append('<text x="40" y="72" font-size="13" fill="#666">планировка, построенная '
                 'агентом: 11 помещений, 178,35 м², высоты 3,0 и 5,0 м</text>')

    for name, _number, box, height, wet in ROOMS:
        x0, y0, x1, y1 = box
        left, top = _px(x0, y1)
        right, bottom = _px(x1, y0)
        w, h = right - left, bottom - top
        parts.append(f'<rect x="{left:.1f}" y="{top:.1f}" width="{w:.1f}" height="{h:.1f}" '
                     f'fill="{_room_fill(name, wet)}" stroke="#b9b0a2"/>')
        cx, cy = left + w / 2, top + h / 2
        narrow = w < 3.0 * SCALE
        if narrow:  # corridors: run the label along the corridor
            lines = [name, f"{area(box):.1f} м² · {height:.1f} м"]
            for index, line in enumerate(lines):
                parts.append(f'<text x="0" y="0" font-size="11" text-anchor="middle" '
                             f'fill="#333" transform="translate({cx:.1f} {cy - 6 + index * 16:.1f}) '
                             f'rotate(-90)">{line}</text>')
        else:
            parts.append(f'<text x="{cx:.1f}" y="{cy - 5:.1f}" font-size="13" '
                         f'text-anchor="middle" fill="#222">{name}</text>')
            parts.append(f'<text x="{cx:.1f}" y="{cy + 13:.1f}" font-size="12" '
                         f'text-anchor="middle" fill="#555">{area(box):.1f} м² · {height:.1f} м</text>')
            if wet and h > 2.0 * SCALE:
                parts.append(f'<text x="{cx:.1f}" y="{cy + 29:.1f}" font-size="10" '
                             f'text-anchor="middle" fill="#4a7a7a">мокрое помещение</text>')

    left, top = _px(0, HOUSE_D)
    right, bottom = _px(HOUSE_W, 0)
    parts.append(f'<rect x="{left:.1f}" y="{top:.1f}" width="{right - left:.1f}" '
                 f'height="{bottom - top:.1f}" fill="none" stroke="#2f2f2f" stroke-width="9"/>')
    for a, b, c, d in PARTITIONS:
        x1, y1 = _px(a, b)
        x2, y2 = _px(c, d)
        parts.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                     f'stroke="#6f6459" stroke-width="6"/>')

    # dimensions, below and to the left of the plan
    dx0, dy0 = _px(0, -0.8)
    dx1, _ = _px(HOUSE_W, -0.8)
    parts.append(f'<line x1="{dx0:.1f}" y1="{dy0:.1f}" x2="{dx1:.1f}" y2="{dy0:.1f}" stroke="#333"/>')
    parts.append(f'<text x="{(dx0 + dx1) / 2:.1f}" y="{dy0 + 20:.1f}" font-size="13" '
                 f'text-anchor="middle" fill="#333">20,00 м</text>')
    vx, vy0 = _px(-0.8, 0)
    _, vy1 = _px(-0.8, HOUSE_D)
    parts.append(f'<line x1="{vx:.1f}" y1="{vy0:.1f}" x2="{vx:.1f}" y2="{vy1:.1f}" stroke="#333"/>')
    parts.append(f'<text x="{vx - 12:.1f}" y="{(vy0 + vy1) / 2:.1f}" font-size="13" '
                 f'text-anchor="middle" fill="#333" '
                 f'transform="rotate(-90 {vx - 12:.1f} {(vy0 + vy1) / 2:.1f})">10,00 м</text>')

    lx = 1080
    parts.append(f'<text x="{lx}" y="150" font-size="14" font-weight="bold" fill="#333">'
                 f'Условные обозначения</text>')
    for index, (label, color) in enumerate([
            ("гостиная-кухня, потолок 5,0 м", "#f6e7cf"),
            ("спальни", "#dfe8f3"),
            ("мокрые помещения", "#dcecec"),
            ("холлы", "#eeeeee")]):
        y = 175 + index * 26
        parts.append(f'<rect x="{lx}" y="{y}" width="16" height="16" fill="{color}" stroke="#b9b0a2"/>')
        parts.append(f'<text x="{lx + 26}" y="{y + 13}" font-size="12" fill="#333">{label}</text>')

    parts.append(f'<text x="{lx}" y="320" font-size="14" font-weight="bold" fill="#333">'
                 f'Конструкции</text>')
    notes = [
        "Фундамент — плита 300 мм,",
        "ростверк 400 × 400 по периметру,",
        "утепление цоколя ППС 100 мм.",
        "",
        "Наружные стены 370 мм:",
        "80 полированный бетон / 150 вата /",
        "140 железобетон.",
        "",
        "Перегородки 190 мм:",
        "20 штукатурка / 150 газобетон / 20.",
        "",
        "Кровля: плиты пустотные 220 мм,",
        "ЭППС 200 мм, стяжка 80 мм с разуклонкой,",
        "гидроизоляция наплавляемая в два слоя.",
        "",
        "Парапеты 700 мм — продолжение",
        "наружного слоя стен; кровельный пирог",
        "примыкает к парапетам.",
    ]
    for index, line in enumerate(notes):
        parts.append(f'<text x="{lx}" y="{348 + index * 19}" font-size="12" fill="#333">{line}</text>')

    parts.append('</svg>')
    Path(path).write_text("\n".join(parts), encoding="utf-8")
    print(f"\n  План сохранён: {path}")


NOTES = [
    "Фундамент — плита 300 мм, ростверк 400 × 400 по периметру, утепление цоколя ППС 100 мм.",
    "Наружные стены 370 мм: 80 полированный бетон / 150 базальтовая вата / 140 железобетон.",
    "Перегородки 190 мм: 20 штукатурка / 150 газобетон / 20 штукатурка.",
    "Кровля: пустотные плиты 220 мм, ЭППС 200 мм, стяжка 80 мм с разуклонкой, "
    "гидроизоляция в два слоя.",
    "Парапеты 700 мм — продолжение наружного слоя стен; пирог примыкает к парапетам.",
]


def plan_spec() -> dict:
    """The same layout as data for archicad_plan_read / archicad_plan_draw."""
    rooms = [{"name": name, "number": number, "height": height, "box": list(box),
              "category": "мокрое" if wet else ""}
             for name, number, box, height, wet in ROOMS]
    walls = [{"x1": x1, "y1": y1, "x2": x2, "y2": y2, "thickness": EXT_T, "kind": "exterior",
              "composite": "Наружная стена 370"}
             for x1, y1, x2, y2, _height in EXTERIOR]
    walls += [{"x1": x1, "y1": y1, "x2": x2, "y2": y2, "thickness": PART_T,
               "composite": "Перегородка 190"} for x1, y1, x2, y2 in PARTITIONS]
    return {"title": "Индивидуальный жилой дом · 20 × 10 м",
            "subtitle": "планировка, построенная агентом: 11 помещений, 178,35 м²",
            "rooms": rooms, "walls": walls, "notes": NOTES}


def export_plan_sheets() -> None:
    """Read the plan back from the model, then draw it: PDF, JPG, SVG."""
    try:  # the real path: zones and walls come out of the model that was just built
        read = server.archicad_plan_read(port=int(os.environ["ARCHICAD_MCP_PORT"]),
                                         as_markdown=True)
        spec, origin = read["plan"], "из модели"
        spec["subtitle"] = "планировка, построенная агентом: 11 помещений, 178,35 м²"
        spec["notes"] = NOTES          # the model has the geometry, the brief has the words
    except Exception as exc:  # no model at hand: fall back to the layout data
        spec, origin = plan_spec(), f"из описания ({exc})"
    totals = next((line for line in read["markdown"].splitlines()
                   if line.startswith("Итого")), "")
    print(f"\n  Разбор плана ({origin}): {totals} · "
          f"стен {read['summary']['wallLength']} м")
    for output, path in (("pdf", "docs/house_plan.pdf"), ("jpg", "docs/house_plan.jpg")):
        try:
            result = server.archicad_plan_draw(plan=spec, output=output, path=path,
                                               title="Индивидуальный жилой дом · 20 × 10 м",
                                               paper="A3", dpi=200)
            size = f"{result['pixels'][0]}×{result['pixels'][1]} px" if result["pixels"] else "вектор"
            print(f"  Лист {output.upper()}: {path} · {size} · "
                  f"{result['bytes'] / 1024:.0f} КБ")
        except Exception as exc:  # the plan extra is optional
            print(f"  Лист {output.upper()}: пропущен — {exc}")


def main() -> int:
    sim = SimArchicad().start()
    os.environ["ARCHICAD_MCP_PORT"] = str(sim.port)
    try:
        plan()
        guids = build_shell(sim)
        build_layout(sim, guids)
        ok = verify(sim)
        draw_plan()
        export_plan_sheets()
    finally:
        sim.stop()

    print("\n" + "=" * 70)
    print(f"Вызовов инструментов: {len(_trace)}  ·  элементов в модели: "
          f"{len(sim.walls)} стен, {len(sim.slabs)} плит, {len(sim.beams)} балок, {len(sim.zones)} помещений")
    print("=" * 70)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
