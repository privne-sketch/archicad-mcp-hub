"""Drafting sheets: one layer per sheet, and annotations that do not overlap.

Two rules make a sheet readable, and both are enforced here instead of being left to
the model's memory:

1. **Every sheet gets its own layer.** Labels, hatches, zones, dimensions and area texts drawn
   for «План напольных покрытий» live on ``Чертёж · План напольных покрытий``; when another
   sheet is drafted, that layer is switched off, so annotations of different sheets never
   pile up in one view. :func:`ensure_sheet_layer` creates the layer and hides the others.

2. **Annotations must not collide.** Two texts, a label over an area text, a dimension over a
   zone stamp — all of that makes a sheet unreadable. Dimension and leader lines *may* cross
   each other, so those pairs are reported as allowed crossings, not as errors.
   :func:`collisions` is a pure function over bounding boxes, so it is tested without Archicad.

The module reads the model only through public Tapir commands (``GetLayers``, ``GetElementsByType``,
``GetDetailsOfElements``, ``Get2DBoundingBoxes``) and changes it only through ``CreateLayers``
and ``ModifyLayers``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

SHEET_LAYER_PREFIX = "Чертёж · "
MAX_LAYER_NAME = 60

# What a sheet's annotation layer carries. Hatching is background: it may lie under a label.
ANNOTATION_TYPES: tuple[str, ...] = ("Label", "Text", "Dimension", "RadialDimension",
                                     "LevelDimension", "AngleDimension", "Zone", "Hatch")
TEXT_TYPES: frozenset[str] = frozenset({"Label", "Text", "Zone"})
LINE_TYPES: frozenset[str] = frozenset({"Dimension", "RadialDimension", "LevelDimension",
                                        "AngleDimension"})
# Hatching may lie under a label, and a room's box covers the whole room, so a label inside it
# is normal: only zone stamps are a problem, and they come as their own text elements.
BACKGROUND_TYPES: frozenset[str] = frozenset({"Hatch", "Zone"})

TEXT_KEYS = ("textContent", "text", "content", "dimensionTexts", "name", "numberStr", "id")


class DraftingError(ValueError):
    """A sheet or layer name cannot be used."""


def sheet_layer_name(sheet: str) -> str:
    """Layer name for a sheet: ``Чертёж · <sheet>``, trimmed to what Archicad accepts."""
    title = " ".join(str(sheet or "").split())
    if not title:
        title = "Лист"
    name = f"{SHEET_LAYER_PREFIX}{title}"
    if len(name) > MAX_LAYER_NAME:
        keep = MAX_LAYER_NAME - len(SHEET_LAYER_PREFIX) - 1
        name = f"{SHEET_LAYER_PREFIX}{title[:keep].rstrip()}…"
    return name


def _layer_name(layer: dict) -> str:
    return str(layer.get("name") or layer.get("attributeId", {}).get("guid") or "")


def layers(client) -> list[dict]:
    """Every layer of the project as ``{attributeId, index, name, isHidden, isLocked}``."""
    answer = client.run("GetLayers", {}, tapir=True) or {}
    result = []
    for item in answer.get("layers", []):
        if item.get("error") or "name" not in item:
            continue
        result.append({
            "attributeId": (item.get("attributeId") or {}).get("guid", ""),
            "index": item.get("index"),
            "name": item["name"],
            "isHidden": bool(item.get("isHidden")),
            "isLocked": bool(item.get("isLocked")),
        })
    return result


def sheet_layers(client) -> list[dict]:
    """Only the layers that belong to sheets, in index order."""
    own = [layer for layer in layers(client) if layer["name"].startswith(SHEET_LAYER_PREFIX)]
    return sorted(own, key=lambda layer: (layer["index"] if layer["index"] is not None else 0,
                                          layer["name"]))


def ensure_sheet_layer(client, sheet: str, *, dry_run: bool = False,
                      run=None) -> dict[str, Any]:
    """Create the sheet's layer if needed and hide the layers of the other sheets.

    The layer of the sheet itself is shown, so the annotations drawn now are visible while
    drafting; the layers of other sheets are hidden, so they do not bleed into this drawing.
    With ``dry_run`` nothing is sent that changes the project. ``run(command, params)`` executes
    the write commands; the server passes a wrapper that applies its policy, the default calls
    the client directly.
    """
    run = run or (lambda command, params: client.run(command, params, tapir=True))
    name = sheet_layer_name(sheet)
    current = layers(client)
    existing = next((layer for layer in current if layer["name"] == name), None)
    others = [layer for layer in current
              if layer["name"].startswith(SHEET_LAYER_PREFIX) and layer["name"] != name]
    to_hide = [layer for layer in others if not layer["isHidden"]]
    plan: list[tuple[str, dict]] = []
    if existing is None:
        plan.append(("CreateLayers", {"layerDataArray": [{"name": name, "isHidden": False}]}))
    elif existing["isHidden"]:
        plan.append(("ModifyLayers", {"layers": [{"attributeId": {"guid": existing["attributeId"]},
                                                  "isHidden": False}]}))
    if to_hide:
        plan.append(("ModifyLayers", {"layers": [
            {"attributeId": {"guid": layer["attributeId"]}, "isHidden": True} for layer in to_hide]}))
    report: dict[str, Any] = {
        "sheet": sheet,
        "layer": name,
        "created": existing is None,
        "hidden": [layer["name"] for layer in to_hide],
        "sheetLayers": [layer["name"] for layer in sheet_layers(client)] if not plan else
                       [name] + [layer["name"] for layer in others],
        "steps": [{"command": command, "params": params} for command, params in plan],
    }
    if dry_run:
        report["dryRun"] = True
        report["note"] = "Nothing was sent to Archicad. Re-run with dry_run=false to apply."
        return report
    for command, params in plan:
        run(command, params)
    report["sheetLayers"] = [layer["name"] for layer in sheet_layers(client)]
    report["visible"] = name
    hidden_names = ", ".join(layer["name"] for layer in to_hide) or "нет"
    report["note"] = ("Draw this sheet's labels, hatches, zones, dimensions and area texts on "
                      f"'{name}'. The layers of the other sheets are hidden ({hidden_names}), so "
                      "their annotations do not show up in this drawing.")
    return report


# --------------------------------------------------------------------------- #
# Reading annotations
# --------------------------------------------------------------------------- #
def _text_of(details: dict) -> str:
    for key in TEXT_KEYS:
        value = (details or {}).get(key)
        if isinstance(value, list):
            value = value[0] if value else None
        if isinstance(value, dict):
            value = value.get("value")
        if value:
            return str(value)
    return ""


def collect_annotations(client, *, layer: str = "", types: Iterable[str] = ANNOTATION_TYPES,
                        limit: int = 400) -> dict[str, Any]:
    """Annotations of the project with their 2D boxes: ``{items, counts, layers, missing}``.

    ``layer`` keeps only the elements on that layer. Items are ``{elementId, type, id, text,
    layer, bbox}`` with the box in model metres as ``[x1, y1, x2, y2]``.
    """
    all_layers = layers(client)
    index_to_name = {layer_["index"]: layer_["name"] for layer_ in all_layers}
    hidden = {layer_["name"] for layer_ in all_layers if layer_["isHidden"]}
    items: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    missing: list[str] = []
    for element_type in types:
        elements = (client.run("GetElementsByType", {"elementType": element_type},
                               tapir=True) or {}).get("elements") or []
        if not elements:
            continue
        details = (client.run("GetDetailsOfElements", {
            "elements": elements,
            "fields": ["elementId", "type", "id", "layerIndex", "details"]}, tapir=True) or {})
        by_id = {row.get("elementId", {}).get("guid"): row
                 for row in details.get("detailsOfElements") or []}
        boxes = (client.run("Get2DBoundingBoxes", {"elements": elements}, tapir=True)
                 or {}).get("boundingBoxes2D") or []
        box_by_id = {row.get("elementId", {}).get("guid"): row.get("bbox2D")
                     for row in boxes if not row.get("error")}
        for element in elements[:limit]:
            guid = element.get("elementId", {}).get("guid")
            row = by_id.get(guid, {})
            name = index_to_name.get(row.get("layerIndex"))
            if layer and name != layer:
                continue
            if not layer and name in hidden:
                continue  # a hidden sheet is not on the drawing, so it cannot collide
            box = box_by_id.get(guid)
            if not box:
                missing.append(guid or "")
                continue
            items.append({
                "elementId": guid,
                "type": row.get("type", element_type),
                "id": row.get("id", ""),
                "text": _text_of(row.get("details") or {}),
                "layer": name or "",
                "bbox": [box.get("xMin", 0.0), box.get("yMin", 0.0),
                         box.get("xMax", 0.0), box.get("yMax", 0.0)],
            })
    for item in items:
        counts[item["type"]] = counts.get(item["type"], 0) + 1
    return {"items": items, "counts": counts,
            "layers": sorted({item["layer"] for item in items if item["layer"]}),
            "hiddenLayers": sorted(hidden),
            "missing": missing}


# --------------------------------------------------------------------------- #
# Collisions
# --------------------------------------------------------------------------- #
def _overlap(a: list[float], b: list[float]) -> tuple[float, float]:
    """Width and height of the intersection of two boxes; (0, 0) when they do not overlap."""
    width = min(a[2], b[2]) - max(a[0], b[0])
    height = min(a[3], b[3]) - max(a[1], b[1])
    return (max(width, 0.0), max(height, 0.0))


def _area(box: list[float]) -> float:
    return max(box[2] - box[0], 0.0) * max(box[3] - box[1], 0.0)


def _describe(item: dict) -> str:
    label = item.get("text") or item.get("id") or item.get("elementId") or ""
    return f"{item.get('type')} «{label}»".strip()


def collisions(items: list[dict], *, tolerance: float = 0.0,
               limit: int = 50) -> dict[str, Any]:
    """Overlapping annotation pairs, with allowed crossings reported separately.

    Two texts, a label and a zone stamp, a dimension over a text — these are errors. Two
    dimension (or leader) lines crossing is normal on a sheet, so those pairs go to
    ``allowedCrossings``. Hatching is background and zones adjoin each other, so both are
    reported under ``ignored`` instead of as errors.

    Args:
        items: ``{type, bbox, text, id, elementId}`` as :func:`collect_annotations` returns.
        tolerance: Overlap smaller than this (metres) does not count; default 0.
        limit: Maximum number of collision pairs in the answer.

    Returns:
        ``ok`` (no collisions), ``collisions`` with the pair, the overlap and a move
        suggestion, ``allowedCrossings``, ``ignored``, ``checked`` and ``tolerance``.
    """
    found: list[dict[str, Any]] = []
    allowed: list[dict[str, Any]] = []
    ignored = 0
    for index, first in enumerate(items):
        for second in items[index + 1:]:
            if first.get("elementId") and first["elementId"] == second.get("elementId"):
                continue
            types = {first.get("type"), second.get("type")}
            width, height = _overlap(first["bbox"], second["bbox"])
            area = width * height
            if area <= 0 or width <= tolerance or height <= tolerance:
                continue
            if types & BACKGROUND_TYPES:
                ignored += 1  # a hatch may lie under a label
                continue
            if types <= LINE_TYPES:
                allowed.append({"a": _describe(first), "b": _describe(second),
                                "note": "Размерные и выносные линии могут пересекаться."})
                continue
            if types == {"Zone"}:
                ignored += 1  # rooms adjoin; their stamps are reported as text overlaps
                continue
            smaller = min(_area(first["bbox"]), _area(second["bbox"])) or area
            ratio = round(area / smaller, 3)
            shift_x = width + tolerance  # moving the second item right clears the first
            shift_y = height + tolerance
            direction, shift = ("вправо", shift_x) if shift_x <= shift_y else ("вниз", shift_y)
            found.append({
                "a": _describe(first), "b": _describe(second),
                "typeA": first.get("type"), "typeB": second.get("type"),
                "elementA": first.get("elementId"), "elementB": second.get("elementId"),
                "overlapArea": round(area, 4), "overlapRatio": ratio,
                "severity": "error" if ratio >= 0.15 else "warning",
                "suggestion": f"Сдвинуть {second.get('id') or second.get('elementId')} "
                              f"{direction} на {shift:.3f} м",
            })
    found.sort(key=lambda item: (-item["overlapRatio"], item["a"]))
    return {
        "ok": not found,
        "checked": len(items),
        "collisions": found[:limit],
        "collisionCount": len(found),
        "allowedCrossings": allowed[:limit],
        "allowedCrossingCount": len(allowed),
        "ignored": ignored,
        "tolerance": tolerance,
        "note": None if found else "Наложений нет: тексты, марки, площади и размеры не пересекаются.",
    }


def stray_annotations(items: list[dict], layer: str) -> list[dict]:
    """Annotations drawn outside the sheet's own layer — the rule they break is explicit."""
    return [item for item in items if item.get("layer") != layer]


__all__ = [
    "ANNOTATION_TYPES",
    "BACKGROUND_TYPES",
    "DraftingError",
    "LINE_TYPES",
    "MAX_LAYER_NAME",
    "SHEET_LAYER_PREFIX",
    "TEXT_TYPES",
    "collisions",
    "collect_annotations",
    "ensure_sheet_layer",
    "layers",
    "sheet_layer_name",
    "sheet_layers",
    "stray_annotations",
]
