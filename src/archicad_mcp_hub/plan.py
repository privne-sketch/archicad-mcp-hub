"""Floor plans: break a model down into rooms and walls, then draw a plan sheet.

Two halves, one data model in between.

**Reading** (:func:`plan_from_archicad`, :func:`plan_from_dict`) turns what is in
the model - zones with their polygons, walls with their thickness and composite -
into a :class:`Plan`: rooms with areas and ceiling heights, walls with lengths.
That is the "разбор плана": what the plan actually contains, as numbers.

**Drawing** (:func:`to_svg`, :func:`to_pdf`, :func:`to_image`) lays the same
:class:`Plan` out as an architectural sheet: plan to scale, room fills and labels,
overall dimensions, an explication table, a legend, a scale bar and a north arrow.

Everything is authored in **millimetres on paper** (``viewBox="0 0 420 297"`` for
A3), so the same SVG is physically correct in a browser, in a PDF and on paper.

Vector PDF comes from ``svglib`` + ``reportlab`` (github.com/deeplook/svglib):
pure Python, no Cairo, works on Windows where Archicad runs. Raster output (JPG,
PNG) renders that vector PDF with ``pypdfium2`` at the requested DPI, so a JPEG
and a PDF of one plan always agree line for line.

Both are optional dependencies: install them with ``pip install
archicad-mcp-hub[plan]``. Without them the SVG renderer still works.
"""

from __future__ import annotations

import io
import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

Point = tuple[float, float]

# --------------------------------------------------------------------------- #
# Geometry
# --------------------------------------------------------------------------- #


class PlanError(RuntimeError):
    """Raised when a plan cannot be read or drawn; the message says what to do."""


def polygon_area(points: Sequence[Sequence[float]]) -> float:
    """Signed area by the shoelace formula; the caller takes the absolute value."""
    total = 0.0
    count = len(points)
    for index in range(count):
        x1, y1 = points[index][0], points[index][1]
        x2, y2 = points[(index + 1) % count][0], points[(index + 1) % count][1]
        total += x1 * y2 - x2 * y1
    return total / 2.0


def polygon_perimeter(points: Sequence[Sequence[float]]) -> float:
    total = 0.0
    count = len(points)
    for index in range(count):
        x1, y1 = points[index][0], points[index][1]
        x2, y2 = points[(index + 1) % count][0], points[(index + 1) % count][1]
        total += math.hypot(x2 - x1, y2 - y1)
    return total


def polygon_bounds(points: Sequence[Sequence[float]]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _as_polygon(value: Any) -> list[Point]:
    """Accept [[x, y], ...], {"x": .., "y": ..}, "x,y" strings - whatever came in."""
    if not value:
        return []
    if isinstance(value, dict):  # {"polygonCoordinates": [...]} or {"x": ..}
        return _as_polygon(value.get("polygonCoordinates") or value.get("points") or value)
    out: list[Point] = []
    for item in value:
        if isinstance(item, dict):
            x, y = item.get("x"), item.get("y")
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            x, y = item[0], item[1]
        elif isinstance(item, str):
            parts = re.split(r"[,;\s]+", item.strip())
            if len(parts) < 2:
                continue
            x, y = parts[0], parts[1]
        else:
            continue
        try:
            out.append((float(x), float(y)))
        except (TypeError, ValueError):
            continue
    return out


# --------------------------------------------------------------------------- #
# Model
# --------------------------------------------------------------------------- #

#: Fill colours by room category. Matched case-insensitively against the
#: category, then against the room name, so "Санузел мастер" is wet even when
#: the caller only set the category to "".
CATEGORY_FILLS: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("мокр", "санузел", "ванная", "туалет", "постироч", "котельн", "wet", "bath"), "#dcecec", "мокрое помещение"),
    (("гостиная", "кухня", "living", "kitchen"), "#f6e7cf", "гостиная-кухня"),
    (("спальн", "bedroom", "жилая"), "#dfe8f3", "жилая комната"),
    (("гардероб", "кладов", "шкаф", "wardrobe"), "#ece4f2", "гардероб / кладовая"),
    (("холл", "коридор", "прихож", "hall", "corridor"), "#eeeeee", "холл"),
)


def category_fill(name: str, category: str = "") -> tuple[str, str]:
    """Return (fill colour, legend label) for a room."""
    haystack = f"{category} {name}".lower()
    for keys, colour, label in CATEGORY_FILLS:
        if any(key in haystack for key in keys):
            return colour, label
    return "#f2f2ee", "прочее"


@dataclass
class Room:
    """One room: a closed polygon in model metres plus what the plan says about it."""

    name: str
    number: str = ""
    polygon: list[Point] = field(default_factory=list)
    height: float | None = None
    category: str = ""

    @property
    def area(self) -> float:
        return abs(polygon_area(self.polygon)) if len(self.polygon) >= 3 else 0.0

    @property
    def perimeter(self) -> float:
        return polygon_perimeter(self.polygon) if len(self.polygon) >= 3 else 0.0

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        return polygon_bounds(self.polygon)

    @property
    def fill(self) -> tuple[str, str]:
        return category_fill(self.name, self.category)

    def to_dict(self) -> dict:
        return {"name": self.name, "number": self.number,
                "polygon": [[round(x, 4), round(y, 4)] for x, y in self.polygon],
                "height": self.height, "category": self.category,
                "area": round(self.area, 3), "perimeter": round(self.perimeter, 3)}


@dataclass
class Wall:
    """One wall: a segment in model metres, with its thickness if the model has it."""

    x1: float
    y1: float
    x2: float
    y2: float
    thickness: float = 0.0
    composite: str = ""
    kind: str = "partition"  # exterior | partition | other
    polygon: list[Point] = field(default_factory=list)

    @property
    def length(self) -> float:
        return math.hypot(self.x2 - self.x1, self.y2 - self.y1)

    def to_dict(self) -> dict:
        return {"x1": round(self.x1, 4), "y1": round(self.y1, 4),
                "x2": round(self.x2, 4), "y2": round(self.y2, 4),
                "thickness": self.thickness, "composite": self.composite,
                "kind": self.kind, "length": round(self.length, 3)}


@dataclass
class Plan:
    """A floor plan: rooms, walls and the text that goes on the sheet."""

    title: str = "План этажа"
    subtitle: str = ""
    rooms: list[Room] = field(default_factory=list)
    walls: list[Wall] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    source: str = "model"  # model | json

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        points: list[Point] = []
        for room in self.rooms:
            points.extend(room.polygon)
        for wall in self.walls:
            points.extend(((wall.x1, wall.y1), (wall.x2, wall.y2)))
            points.extend(wall.polygon)
        if not points:
            return 0.0, 0.0, 10.0, 10.0
        return polygon_bounds(points)

    @property
    def total_area(self) -> float:
        return sum(room.area for room in self.rooms)

    def summary(self) -> dict:
        """The plan as numbers: rooms, areas, wall lengths by kind."""
        by_kind: dict[str, float] = {}
        for wall in self.walls:
            by_kind[wall.kind] = by_kind.get(wall.kind, 0.0) + wall.length
        return {
            "title": self.title,
            "rooms": len(self.rooms),
            "totalArea": round(self.total_area, 3),
            "totalAreaSqm": round(self.total_area, 3),
            "walls": {kind: round(length, 3) for kind, length in sorted(by_kind.items())},
            "wallLength": round(sum(by_kind.values()), 3),
            "bounds": [round(value, 3) for value in self.bounds],
            "sizeM": [round(self.bounds[2] - self.bounds[0], 3),
                      round(self.bounds[3] - self.bounds[1], 3)],
        }

    def to_dict(self) -> dict:
        return {"title": self.title, "subtitle": self.subtitle,
                "source": self.source,
                "rooms": [room.to_dict() for room in self.rooms],
                "walls": [wall.to_dict() for wall in self.walls],
                "notes": list(self.notes),
                "summary": self.summary()}


# --------------------------------------------------------------------------- #
# Builders
# --------------------------------------------------------------------------- #


def plan_from_dict(spec: dict) -> Plan:
    """Build a plan from plain data - what an agent already has in its context.

    ``rooms`` take either ``polygon`` ([[x, y], ...] in metres) or ``box``
    ([x0, y0, x1, y1]); ``walls`` take a segment and a thickness.
    """
    if not isinstance(spec, dict):
        raise PlanError("plan must be an object with 'rooms' and optionally 'walls'.")
    rooms: list[Room] = []
    for item in spec.get("rooms") or []:
        if not isinstance(item, dict):
            continue
        polygon = _as_polygon(item.get("polygon"))
        if not polygon and item.get("box"):
            x0, y0, x1, y1 = [float(value) for value in item["box"]]
            polygon = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        if len(polygon) < 3:
            raise PlanError(f"Room '{item.get('name', '?')}' needs a polygon or a box "
                            f"with at least three points.")
        height = item.get("height")
        rooms.append(Room(name=str(item.get("name") or "Помещение"),
                          number=str(item.get("number") or ""),
                          polygon=polygon,
                          height=float(height) if height is not None else None,
                          category=str(item.get("category") or "")))
    walls: list[Wall] = []
    for item in spec.get("walls") or []:
        if not isinstance(item, dict):
            continue
        try:
            x1, y1, x2, y2 = (float(item[key]) for key in ("x1", "y1", "x2", "y2"))
        except (KeyError, TypeError, ValueError) as exc:
            raise PlanError(f"Wall {item} needs x1, y1, x2, y2 in metres.") from exc
        thickness = float(item.get("thickness") or 0.0)
        walls.append(Wall(x1=x1, y1=y1, x2=x2, y2=y2, thickness=thickness,
                          composite=str(item.get("composite") or ""),
                          kind=str(item.get("kind") or "partition"),
                          polygon=_as_polygon(item.get("polygon"))))
    if not rooms and not walls:
        raise PlanError("The plan has no rooms and no walls: nothing to draw.")
    return Plan(title=str(spec.get("title") or "План этажа"),
                subtitle=str(spec.get("subtitle") or ""),
                rooms=rooms, walls=walls,
                notes=[str(note) for note in spec.get("notes") or []],
                source="json")


def _detail_payload(entry: dict) -> dict:
    """One element's details, whether the server wraps them in data/success or not."""
    data = entry.get("data") if isinstance(entry, dict) else None
    return data if isinstance(data, dict) else (entry if isinstance(entry, dict) else {})


def _text(value: Any) -> str:
    """A name that may come as a string or as {"name": ...} (categories, composites)."""
    if isinstance(value, dict):
        return str(value.get("name") or value.get("categoryName") or "")
    return str(value or "")


def _zone_polygon(detail: dict) -> list[Point]:
    """Zone geometry, in the order the add-ons are known to return it.

    Tapir's ZoneDetails carries ``polygon`` and ``holes``; older builds and other
    add-ons use ``floorPlanPolygons`` or ``geometry.polygonCoordinates``. Each of
    them may be a bare point list, a list of polygons (outer boundary first) or a
    ``{"polygonCoordinates": [...]}`` object.
    """
    candidates = [detail.get(key) for key in
                  ("polygon", "polygonCoordinates", "floorPlanPolygons", "polygons")]
    geometry = detail.get("geometry")
    if isinstance(geometry, dict):
        candidates.append(geometry.get("polygonCoordinates"))
    for value in candidates:
        if not value:
            continue
        if isinstance(value, list) and value and isinstance(value[0], list) \
                and len(value[0]) >= 2 and not isinstance(value[0][0], (list, tuple)):
            # A bare point list: [[x, y], [x, y], ...]
            polygon = _as_polygon(value)
        elif isinstance(value, list) and value and isinstance(value[0], (list, tuple)):
            # A list of polygons: the outer boundary comes first, the rest are holes.
            polygon = _as_polygon(value[0])
        else:
            polygon = _as_polygon(value)
        if len(polygon) >= 3:
            return polygon
    return []


def mark_exterior_walls(walls: list[Wall], tolerance: float = 0.05) -> None:
    """Flag the walls that run along the outer contour as exterior.

    The API does not always say which wall is outside, and a plan needs to know: the
    envelope is drawn dark and thick, partitions lighter. A wall counts as exterior
    when both of its endpoints sit on the same edge of the plan's bounding box.
    """
    if not walls:
        return
    xs = [x for wall in walls for x in (wall.x1, wall.x2)]
    ys = [y for wall in walls for y in (wall.y1, wall.y2)]
    minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
    for wall in walls:
        if wall.kind == "exterior":
            continue
        ends = ((wall.x1, wall.y1), (wall.x2, wall.y2))
        for axis, edge in (("x", minx), ("x", maxx), ("y", miny), ("y", maxy)):
            if all(abs((point[0] if axis == "x" else point[1]) - edge) <= tolerance
                   for point in ends):
                wall.kind = "exterior"
                break


def plan_from_archicad(client: Any, *, types: Sequence[str] = ("Zone", "Wall"),
                       floor: int = 0, limit: int = 2000) -> tuple[Plan, list[str]]:
    """Read a plan out of the open model: zones become rooms, walls become walls.

    Works through two Tapir commands only - ``GetElementsByType`` for the GUIDs and
    ``GetDetailsOfElements`` for names, areas and polygons - so it runs on any
    Archicad with the Tapir add-on. Warnings (not errors) come back for whatever the
    model could not supply, because a plan without polygons still has a table.

    ``floor`` keeps one storey: a plan of the ground floor must not draw the parapets
    of the roof or the insulation of the basement, so elements whose ``floorIndex``
    is known and different are left out.
    """
    warnings: list[str] = []
    guids: list[str] = []
    for element_type in types:
        try:
            result = client.run("GetElementsByType", {"elementType": element_type}, tapir=True)
        except Exception as exc:  # the add-on may not know this type at all
            warnings.append(f"{element_type}: {exc}")
            continue
        elements = (result or {}).get("elements") or []
        for element in elements[:limit]:
            guid = ((element.get("elementId") or {}).get("guid")) if isinstance(element, dict) else None
            if guid:
                guids.append(guid)
    if not guids:
        warnings.append("No zones or walls found in the model.")
        return Plan(source="model"), warnings

    details: list[dict] = []
    try:
        result = client.run("GetDetailsOfElements",
                            {"elements": [{"elementId": {"guid": guid}} for guid in guids]},
                            tapir=True)
        details = [entry for entry in (result or {}).get("elements") or [] if isinstance(entry, dict)]
    except Exception as exc:
        raise PlanError(f"Could not read element details: {exc}") from exc

    rooms: list[Room] = []
    walls: list[Wall] = []
    for entry in details:
        if entry.get("success") is False:
            continue
        detail = _detail_payload(entry)
        element_type = str(detail.get("type") or "")
        storey = detail.get("floorIndex")
        if storey is not None and int(storey) != int(floor):
            continue
        if element_type == "Zone":
            polygon = _zone_polygon(detail)
            area = detail.get("area")
            height = detail.get("height") or detail.get("roomHeight")
            name = str(detail.get("name") or detail.get("zoneName") or "Помещение")
            if not polygon and area:
                warnings.append(f"Zone '{name}' has no polygon in its details; "
                                f"it is listed in the table but not drawn.")
            rooms.append(Room(name=name,
                              number=str(detail.get("numberStr") or detail.get("number") or ""),
                              polygon=polygon,
                              height=float(height) if height is not None else None,
                              category=_text(detail.get("category"))))
        elif element_type == "Wall":
            begin = detail.get("begCoordinate") or detail.get("startCoordinate") or {}
            end = detail.get("endCoordinate") or {}
            try:
                x1, y1 = float(begin["x"]), float(begin["y"])
                x2, y2 = float(end["x"]), float(end["y"])
            except (KeyError, TypeError, ValueError):
                polygon = _as_polygon(detail.get("floorPlanPolygons"))
                if len(polygon) >= 3:
                    (x0, y0), (x1, y1) = polygon[0], polygon[1]
                    x2, y2 = polygon[2][0], polygon[2][1]
                    walls.append(Wall(x1=x0, y1=y0, x2=x2, y2=y2, polygon=polygon))
                else:
                    warnings.append("A wall in the model has no readable geometry.")
                continue
            composite = _text(detail.get("composite") or detail.get("compositeName"))
            thickness = detail.get("thickness")
            if thickness is None and isinstance(composite, str) and composite:
                thickness = None
            walls.append(Wall(x1=x1, y1=y1, x2=x2, y2=y2,
                              thickness=float(thickness) if thickness is not None else 0.0,
                              composite=str(composite),
                              kind="exterior" if detail.get("outside") or detail.get("isExternal")
                              else "partition"))

    mark_exterior_walls(walls)
    if not rooms and not walls:
        warnings.append("The model has zones and walls, but none of them returned geometry.")
    return Plan(source="model", rooms=rooms, walls=walls), warnings


def plan_to_markdown(plan: Plan) -> str:
    """The explication as a Markdown table - the form an agent can quote verbatim."""
    lines = [f"**{plan.title}**", ""]
    if plan.subtitle:
        lines += [plan.subtitle, ""]
    lines += ["| № | Помещение | Площадь, м² | Высота, м |", "|---|---|---|---|"]
    for room in plan.rooms:
        height = f"{room.height:.2f}".replace(".", ",") if room.height else "—"
        lines.append(f"| {room.number or '—'} | {room.name} | "
                     f"{room.area:.2f}".replace(".", ",") + f" | {height} |")
    lines += ["", f"Итого: {len(plan.rooms)} помещений, "
              f"{plan.total_area:.2f}".replace(".", ",") + " м²."]
    if plan.walls:
        by_kind: dict[str, float] = {}
        for wall in plan.walls:
            by_kind[wall.kind] = by_kind.get(wall.kind, 0.0) + wall.length
        parts = ", ".join(f"{kind} {length:.2f}".replace(".", ",") + " м"
                          for kind, length in sorted(by_kind.items()))
        lines += ["", f"Стены: {parts}."]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Sheet layout
# --------------------------------------------------------------------------- #

#: Paper sizes in millimetres (landscape).
PAPER: dict[str, tuple[float, float]] = {
    "A6": (148.0, 105.0), "A5": (210.0, 148.0), "A4": (297.0, 210.0),
    "A3": (420.0, 297.0), "A2": (594.0, 420.0),
    "Letter": (279.4, 215.9), "Legal": (355.6, 215.9), "Tabloid": (431.8, 279.4),
}

#: Standard architectural scales, as denominators. The largest scale (smallest
#: denominator) that fits the sheet is used, so a plan prints at 1:100 rather than
#: some unrepeatable 1:87.
SCALES = (20, 25, 50, 75, 100, 125, 150, 200, 250, 500, 1000)

def resolve_paper(paper: str | None) -> str:
    """'a3', 'A3' and 'Letter' all resolve to the key PAPER knows."""
    wanted = (paper or "A3").strip().lower()
    for key in PAPER:
        if key.lower() == wanted:
            return key
    raise PlanError(f"Unknown paper '{paper}'. Use one of: {', '.join(sorted(PAPER))}.")


MARGIN = 10.0
HEADER_H = 26.0
FOOTER_H = 16.0
COLUMN_W = 118.0      # explication, legend and notes on the right
DIM_OFFSET = 8.0      # millimetres between the plan and its overall dimensions

INK = "#1a1a1a"
MUTED = "#666666"
RULE = "#9a9a9a"
WALL_EXT = "#3a3a3a"
WALL_INT = "#6f6459"
ROOM_LINE = "#b9b0a2"

FONT = "DejaVu Sans"


def _fmt(value: float, digits: int = 2) -> str:
    """Metres the Russian way: 20,00 м."""
    return f"{value:.{digits}f}".replace(".", ",")


def _wrap(text: str, max_chars: int) -> list[str]:
    words, lines, current = text.split(), [], ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) > max_chars and current:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines or [""]


def _esc(text: Any) -> str:
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def choose_scale(width_mm: float, height_mm: float, model_w: float, model_h: float) -> int:
    """Largest standard scale whose millimetres-per-metre still fit the frame."""
    for denominator in SCALES:
        mm_per_m = 1000.0 / denominator
        if model_w * mm_per_m <= width_mm and model_h * mm_per_m <= height_mm:
            return denominator
    return SCALES[-1]


def _wall_polygon(wall: Wall, half_width: float) -> list[Point]:
    """The wall body as a quadrilateral, so poché is exact even on a diagonal."""
    dx, dy = wall.x2 - wall.x1, wall.y2 - wall.y1
    length = math.hypot(dx, dy) or 1.0
    nx, ny = -dy / length * half_width, dx / length * half_width
    return [(wall.x1 + nx, wall.y1 + ny), (wall.x2 + nx, wall.y2 + ny),
            (wall.x2 - nx, wall.y2 - ny), (wall.x1 - nx, wall.y1 - ny)]


def _label_lines(text: str, width_mm: float, size: float) -> list[str]:
    """Wrap a room name to at most two lines that fit the room."""
    max_chars = max(4, int(width_mm / (size * 0.56)))
    lines = _wrap(text, max_chars)
    if len(lines) > 2:
        lines = lines[:2]
        lines[1] = lines[1][:max_chars - 1].rstrip() + "…"
    return lines


def to_svg(plan: Plan, *, paper: str = "A3", scale: int | str = "auto",
           title: str = "", sheet_date: str | None = None, sheet_no: str = "1") -> str:
    """Lay the plan out on a sheet and return it as SVG (millimetres, viewBox in mm)."""
    key = resolve_paper(paper)
    page_w, page_h = PAPER[key]
    if title:
        plan = Plan(title=title, subtitle=plan.subtitle, rooms=plan.rooms, walls=plan.walls,
                    notes=plan.notes, source=plan.source)
    sheet_date = sheet_date or date.today().strftime("%d.%m.%Y")

    minx, miny, maxx, maxy = plan.bounds
    model_w = max(maxx - minx, 1e-6)
    model_h = max(maxy - miny, 1e-6)

    frame_x, frame_y = MARGIN, HEADER_H + 4
    frame_w = page_w - MARGIN - COLUMN_W - 8 - MARGIN
    frame_h = page_h - frame_y - FOOTER_H - 4
    # Room for the two overall dimensions, drawn a fixed distance from the plan.
    left_pad, top_pad, bottom_pad = DIM_OFFSET + 6.0, 4.0, DIM_OFFSET + 8.0
    avail_w = frame_w - left_pad - 4.0
    avail_h = frame_h - bottom_pad - top_pad
    denominator = choose_scale(avail_w, avail_h, model_w, model_h) if scale == "auto" \
        else int(scale)
    mm_per_m = 1000.0 / denominator

    plan_w, plan_h = model_w * mm_per_m, model_h * mm_per_m
    ox = frame_x + left_pad + (avail_w - plan_w) / 2

    # Notes go under the plan when plan, dimensions and notes fit the frame; the
    # whole block is then centred vertically. A plan that fills the frame pushes
    # the notes into the right column instead.
    wrapped = [line for note in plan.notes for line in _wrap(str(note), int(frame_w / 1.35))]
    notes_below = bool(wrapped) and (
        plan_h + DIM_OFFSET + 10 + 12 + 4.2 * len(wrapped) <= frame_h - 8)
    notes_block = 12 + 4.2 * len(wrapped) if notes_below else 0.0
    block_h = plan_h + DIM_OFFSET + 10 + notes_block
    oy = frame_y + top_pad + max(0.0, (frame_h - top_pad - bottom_pad - block_h) / 2)

    def px(x: float, y: float) -> Point:
        """Model metres to sheet millimetres, north up."""
        return ox + (x - minx) * mm_per_m, oy + (maxy - y) * mm_per_m

    def pts(points: Iterable[Sequence[float]]) -> str:
        return " ".join(f"{px(p[0], p[1])[0]:.2f},{px(p[0], p[1])[1]:.2f}" for p in points)

    out: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{page_w:g}mm" height="{page_h:g}mm" '
        f'viewBox="0 0 {page_w:g} {page_h:g}" font-family="{FONT}">',
        f'<rect width="{page_w:g}" height="{page_h:g}" fill="#ffffff"/>',
    ]

    # --- header ---------------------------------------------------------- #
    out.append(f'<text x="{MARGIN}" y="14" font-size="6.2" font-weight="bold" fill="{INK}">'
               f'{_esc(plan.title)}</text>')
    if plan.subtitle:
        out.append(f'<text x="{MARGIN}" y="20" font-size="3" fill="{MUTED}">'
                   f'{_esc(plan.subtitle)}</text>')
    meta = f"М 1:{denominator} · {key} · {sheet_date}"
    out.append(f'<text x="{page_w - MARGIN}" y="14" font-size="3" text-anchor="end" '
               f'fill="{MUTED}">{_esc(meta)}</text>')
    out.append(f'<line x1="{MARGIN}" y1="23.5" x2="{page_w - MARGIN}" y2="23.5" '
               f'stroke="{INK}" stroke-width="0.5"/>')

    # --- rooms ----------------------------------------------------------- #
    for room in plan.rooms:
        if len(room.polygon) < 3:
            continue
        fill, _legend = room.fill
        out.append(f'<polygon points="{pts(room.polygon)}" fill="{fill}" '
                   f'stroke="{ROOM_LINE}" stroke-width="0.25"/>')

    # --- walls ----------------------------------------------------------- #
    for wall in plan.walls:
        colour = WALL_EXT if wall.kind == "exterior" else WALL_INT
        body = wall.polygon if len(wall.polygon) >= 3 else _wall_polygon(
            wall, max(wall.thickness, 0.001) / 2)
        if len(body) >= 3:
            out.append(f'<polygon points="{pts(body)}" fill="{colour}" stroke="none"/>')

    # --- room labels ----------------------------------------------------- #
    for room in plan.rooms:
        if len(room.polygon) < 3:
            continue
        rx0, ry0, rx1, ry1 = room.bounds
        left, top = px(rx0, ry1)
        right, bottom = px(rx1, ry0)
        cx, cy = (left + right) / 2, (top + bottom) / 2
        width_mm, height_mm = right - left, bottom - top
        if width_mm <= 0 or height_mm <= 0:
            continue
        area_line = f"{_fmt(room.area, 1)} м²" + (
            f" · {_fmt(room.height, 1)} м" if room.height else "")

        # A narrow room (a corridor, a wardrobe) gets its label set along the room.
        if height_mm > width_mm * 1.4 and width_mm < 20.0:
            for index, line in enumerate((room.name, area_line)):
                out.append(f'<g transform="translate({cx:.2f} {cy - 1.4 + index * 4.0:.2f})">'
                           f'<text x="0" y="0" transform="rotate(-90)" font-size="2.6" '
                           f'text-anchor="middle" fill="#333333">{_esc(line)}</text></g>')
            continue

        size = 3.0 if width_mm > 45 else 2.6
        lines = _label_lines(room.name, width_mm - 3.0, size)
        base = cy - (len(lines) - 1) * size * 0.55 - 0.6
        for index, line in enumerate(lines):
            out.append(f'<text x="{cx:.2f}" y="{base + index * size * 1.15:.2f}" '
                       f'font-size="{size}" text-anchor="middle" '
                       f'fill="#222222">{_esc(line)}</text>')
        out.append(f'<text x="{cx:.2f}" y="{base + len(lines) * size * 1.15 + 1.6:.2f}" '
                   f'font-size="2.5" text-anchor="middle" fill="#555555">'
                   f'{_esc(area_line)}</text>')
        if room.height and width_mm > 32 and height_mm > 24:
            out.append(f'<text x="{cx:.2f}" '
                       f'y="{base + len(lines) * size * 1.15 + 5.6:.2f}" font-size="2.2" '
                       f'text-anchor="middle" fill="#4a7a7a">{_esc(room.fill[1])}</text>')

    # --- overall dimensions ---------------------------------------------- #
    dim_y = oy + plan_h + DIM_OFFSET
    left_x, right_x = ox, ox + plan_w
    for x in (left_x, right_x):
        out.append(f'<line x1="{x:.2f}" y1="{oy + plan_h:.2f}" x2="{x:.2f}" '
                   f'y2="{dim_y + 2:.2f}" stroke="{RULE}" stroke-width="0.25"/>')
    out.append(f'<line x1="{left_x:.2f}" y1="{dim_y:.2f}" x2="{right_x:.2f}" '
               f'y2="{dim_y:.2f}" stroke="{INK}" stroke-width="0.3"/>')
    for x in (left_x, right_x):  # architectural ticks at 45 degrees
        out.append(f'<line x1="{x - 0.9:.2f}" y1="{dim_y + 0.9:.2f}" x2="{x + 0.9:.2f}" '
                   f'y2="{dim_y - 0.9:.2f}" stroke="{INK}" stroke-width="0.35"/>')
    out.append(f'<text x="{(left_x + right_x) / 2:.2f}" y="{dim_y - 1.4:.2f}" font-size="3" '
               f'text-anchor="middle" fill="{INK}">{_fmt(maxx - minx)} м</text>')

    dim_x = ox - DIM_OFFSET
    top_y, bottom_y = oy, oy + plan_h
    for y in (top_y, bottom_y):
        out.append(f'<line x1="{ox:.2f}" y1="{y:.2f}" x2="{dim_x - 2:.2f}" y2="{y:.2f}" '
                   f'stroke="{RULE}" stroke-width="0.25"/>')
    out.append(f'<line x1="{dim_x:.2f}" y1="{top_y:.2f}" x2="{dim_x:.2f}" '
               f'y2="{bottom_y:.2f}" stroke="{INK}" stroke-width="0.3"/>')
    for y in (top_y, bottom_y):
        out.append(f'<line x1="{dim_x - 0.9:.2f}" y1="{y + 0.9:.2f}" x2="{dim_x + 0.9:.2f}" '
                   f'y2="{y - 0.9:.2f}" stroke="{INK}" stroke-width="0.35"/>')
    out.append(f'<g transform="translate({dim_x - 2.6:.2f} {(top_y + bottom_y) / 2:.2f})">'
               f'<text x="0" y="0" transform="rotate(-90)" font-size="3" text-anchor="middle" '
               f'fill="{INK}">{_fmt(maxy - miny)} м</text></g>')

    # --- explication ----------------------------------------------------- #
    col_x = page_w - MARGIN - COLUMN_W
    y = HEADER_H + 12
    out.append(f'<text x="{col_x}" y="{y}" font-size="3.6" font-weight="bold" fill="{INK}">'
               f'Экспликация помещений</text>')
    y += 5.5
    out.append(f'<line x1="{col_x}" y1="{y}" x2="{page_w - MARGIN}" y2="{y}" '
               f'stroke="{INK}" stroke-width="0.4"/>')
    y += 4.2
    num_x, name_x, area_x, height_x = col_x + 1, col_x + 8, col_x + 88, col_x + 108
    for x, label, anchor in ((num_x, "№", "start"), (name_x, "Наименование", "start"),
                             (area_x, "Площ., м²", "end"), (height_x, "Выс., м", "end")):
        out.append(f'<text x="{x}" y="{y}" font-size="2.5" text-anchor="{anchor}" '
                   f'fill="{MUTED}">{label}</text>')
    y += 1.2
    out.append(f'<line x1="{col_x}" y1="{y}" x2="{page_w - MARGIN}" y2="{y}" '
               f'stroke="{RULE}" stroke-width="0.25"/>')
    for room in plan.rooms:
        y += 4.4
        out.append(f'<text x="{num_x}" y="{y}" font-size="2.6" fill="#333333">'
                   f'{_esc(room.number or "—")}</text>')
        out.append(f'<text x="{name_x}" y="{y}" font-size="2.6" fill="#333333">'
                   f'{_esc(room.name[:28])}</text>')
        out.append(f'<text x="{area_x}" y="{y}" font-size="2.6" text-anchor="end" '
                   f'fill="#333333">{_fmt(room.area, 1)}</text>')
        out.append(f'<text x="{height_x}" y="{y}" font-size="2.6" text-anchor="end" '
                   f'fill="#333333">'
                   f'{_fmt(room.height, 1) if room.height else "—"}</text>')
    y += 1.2
    out.append(f'<line x1="{col_x}" y1="{y}" x2="{page_w - MARGIN}" y2="{y}" '
               f'stroke="{INK}" stroke-width="0.4"/>')
    y += 4.2
    out.append(f'<text x="{name_x}" y="{y}" font-size="2.6" font-weight="bold" fill="{INK}">'
               f'Итого</text>')
    out.append(f'<text x="{area_x}" y="{y}" font-size="2.6" font-weight="bold" '
               f'text-anchor="end" fill="{INK}">{_fmt(plan.total_area, 1)}</text>')

    # --- legend ---------------------------------------------------------- #
    y += 9
    out.append(f'<text x="{col_x}" y="{y}" font-size="3.2" font-weight="bold" fill="{INK}">'
               f'Условные обозначения</text>')
    seen: dict[str, str] = {}
    for room in plan.rooms:
        fill, label = room.fill
        seen.setdefault(label, fill)
    for label, fill in seen.items():
        y += 5.0
        out.append(f'<rect x="{col_x}" y="{y - 2.6:.2f}" width="4.2" height="3.4" '
                   f'fill="{fill}" stroke="{ROOM_LINE}" stroke-width="0.2"/>')
        out.append(f'<text x="{col_x + 6.4}" y="{y:.2f}" font-size="2.6" fill="#333333">'
                   f'{_esc(label)}</text>')

    # --- notes ----------------------------------------------------------- #
    if wrapped and notes_below:
        ny = dim_y + 10
        out.append(f'<text x="{frame_x}" y="{ny:.2f}" font-size="3.2" font-weight="bold" '
                   f'fill="{INK}">Конструкции</text>')
        for line in wrapped:
            ny += 4.2
            out.append(f'<text x="{frame_x}" y="{ny:.2f}" font-size="2.6" fill="#333333">'
                       f'{_esc(line)}</text>')
    elif wrapped:
        y += 9
        out.append(f'<text x="{col_x}" y="{y:.2f}" font-size="3.2" font-weight="bold" '
                   f'fill="{INK}">Конструкции</text>')
        for line in wrapped:
            y += 4.0
            out.append(f'<text x="{col_x}" y="{y:.2f}" font-size="2.5" fill="#333333">'
                       f'{_esc(line)}</text>')

    # --- scale bar and north arrow --------------------------------------- #
    bar_y = page_h - FOOTER_H - 14
    bar_x = col_x
    segments = 5
    seg_mm = mm_per_m * 1.0
    for index in range(segments):
        colour = INK if index % 2 == 0 else "#ffffff"
        out.append(f'<rect x="{bar_x + index * seg_mm:.2f}" y="{bar_y:.2f}" '
                   f'width="{seg_mm:.2f}" height="1.8" fill="{colour}" '
                   f'stroke="{INK}" stroke-width="0.2"/>')
    for index in range(segments + 1):
        out.append(f'<text x="{bar_x + index * seg_mm:.2f}" y="{bar_y + 4.6:.2f}" '
                   f'font-size="2.2" text-anchor="middle" fill="{MUTED}">{index}</text>')
    out.append(f'<text x="{bar_x + segments * seg_mm + 2:.2f}" y="{bar_y + 4.6:.2f}" '
               f'font-size="2.2" fill="{MUTED}">м</text>')

    arrow_cx, arrow_cy = page_w - MARGIN - 9, bar_y + 1.0
    out.append(f'<circle cx="{arrow_cx:.2f}" cy="{arrow_cy:.2f}" r="6" fill="#ffffff" '
               f'stroke="{INK}" stroke-width="0.3"/>')
    out.append(f'<polygon points="{arrow_cx:.2f},{arrow_cy - 5.2:.2f} '
               f'{arrow_cx - 1.8:.2f},{arrow_cy + 1.4:.2f} '
               f'{arrow_cx:.2f},{arrow_cy - 0.6:.2f} '
               f'{arrow_cx + 1.8:.2f},{arrow_cy + 1.4:.2f}" fill="{INK}"/>')
    out.append(f'<text x="{arrow_cx:.2f}" y="{arrow_cy + 8.6:.2f}" font-size="2.4" '
               f'text-anchor="middle" fill="{INK}">С</text>')

    # --- footer ---------------------------------------------------------- #
    out.append(f'<line x1="{MARGIN}" y1="{page_h - FOOTER_H}" x2="{page_w - MARGIN}" '
               f'y2="{page_h - FOOTER_H}" stroke="{INK}" stroke-width="0.4"/>')
    out.append(f'<text x="{MARGIN}" y="{page_h - 6}" font-size="2.4" fill="{MUTED}">'
               f'archicad-mcp-hub · план по данным модели Archicad</text>')
    out.append(f'<text x="{page_w - MARGIN}" y="{page_h - 6}" font-size="2.4" '
               f'text-anchor="end" fill="{MUTED}">Лист {sheet_no} · '
               f'М 1:{denominator} · {sheet_date}</text>')
    out.append("</svg>")
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# Output formats
# --------------------------------------------------------------------------- #


def backends() -> dict[str, bool]:
    """Which output formats this installation can produce (for `archicad-hub doctor`)."""
    def has(module: str) -> bool:
        try:
            __import__(module)
        except ImportError:
            return False
        return True

    return {"svg": True, "pdf": has("svglib") and has("reportlab"),
            "raster": has("pypdfium2")}


def _pdf_bytes(svg: str) -> bytes:
    """Vector PDF through svglib + reportlab: pure Python, no Cairo, any platform."""
    try:
        from reportlab.graphics import renderPDF
        from svglib.svglib import svg2rlg
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise PlanError(
            "PDF and image output need the 'plan' extra. Install it with: "
            "pip install 'archicad-mcp-hub[plan]'"
        ) from exc
    drawing = svg2rlg(io.StringIO(svg))
    if drawing is None:
        raise PlanError("svglib could not read the generated plan SVG.")
    buffer = io.BytesIO()
    from reportlab.pdfgen.canvas import Canvas

    canvas = Canvas(buffer, pagesize=(drawing.width, drawing.height))
    canvas.setTitle("План этажа")
    renderPDF.draw(drawing, canvas, 0, 0)
    canvas.showPage()
    canvas.save()
    return buffer.getvalue()


def _image_bytes(pdf: bytes, *, dpi: int, fmt: str) -> tuple[bytes, tuple[int, int]]:
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise PlanError(
            "JPG and PNG output need the 'plan' extra. Install it with: "
            "pip install 'archicad-mcp-hub[plan]'"
        ) from exc
    document = pdfium.PdfDocument(pdf)
    page = document[0]
    bitmap = page.render(scale=dpi / 72.0)
    image = bitmap.to_pil()
    if fmt in ("jpg", "jpeg"):
        image = image.convert("RGB")
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=92, optimize=True)
    else:
        buffer = io.BytesIO()
        image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue(), image.size


def to_pdf(plan: Plan, path: str | Path, **kwargs: Any) -> Path:
    """Write a vector PDF sheet and return its path."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(_pdf_bytes(to_svg(plan, **kwargs)))
    return target


def to_image(plan: Plan, path: str | Path, *, dpi: int = 200, **kwargs: Any) -> Path:
    """Write a JPG or PNG sheet (rendered from the vector PDF) and return its path."""
    target = Path(path)
    suffix = target.suffix.lower().lstrip(".")
    fmt = "jpg" if suffix in ("jpg", "jpeg") else "png"
    data, _size = _image_bytes(_pdf_bytes(to_svg(plan, **kwargs)), dpi=dpi, fmt=fmt)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def save(plan: Plan, path: str | Path, *, dpi: int = 200, **kwargs: Any) -> dict:
    """Save by extension: .svg, .pdf, .jpg/.jpeg, .png."""
    target = Path(path)
    suffix = target.suffix.lower().lstrip(".")
    if suffix == "svg":
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(to_svg(plan, **kwargs), encoding="utf-8")
        size = None
    elif suffix == "pdf":
        to_pdf(plan, target, **kwargs)
        size = None
    elif suffix in ("jpg", "jpeg", "png"):
        to_image(plan, target, dpi=dpi, **kwargs)
        try:
            from PIL import Image

            with Image.open(target) as image:
                size = image.size
        except ImportError:  # pragma: no cover
            size = None
    else:
        raise PlanError(f"Unsupported format '{target.suffix}'. Use svg, pdf, jpg or png.")
    return {"path": str(target.resolve()), "format": suffix, "bytes": target.stat().st_size,
            "pixels": list(size) if size else None}
