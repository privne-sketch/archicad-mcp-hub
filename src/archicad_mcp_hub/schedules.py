"""Room schedules from Zones: explication, ТЭП and a GOST sheet with the table.

Clean-room re-implementation of a mechanism commercial Archicad add-ons offer (the
LabPP ТЭП / room-schedule applications, the МАСТЕРПРОЕКТ documentation template):
zones are read through the public Tapir commands, summed per category and storey,
written to CSV, XLSX, SVG or PDF and - like LabPP does - can be stored in Project Info
fields, where autotexts pick them up in every layout. Nothing here comes from those
products; only the public Archicad API is used.
"""

from __future__ import annotations

import csv
import zipfile
from pathlib import Path

from . import gost

# ZoneQuantities keys that hold an area, with a Russian label for the table header.
AREA_KINDS = {
    "area": "Площадь, м²",
    "netArea": "Площадь без вычетов, м²",
    "calculatedArea": "Расчётная площадь, м²",
}

# Zone categories a documentation template usually starts with; names are free.
DEFAULT_CATEGORIES = [
    {"name": "Жилые", "categoryCode": "Ж", "color": {"red": 0.95, "green": 0.85, "blue": 0.6}},
    {"name": "Общественные", "categoryCode": "О", "color": {"red": 0.7, "green": 0.85, "blue": 0.95}},
    {"name": "Вспомогательные", "categoryCode": "В", "color": {"red": 0.8, "green": 0.95, "blue": 0.8}},
    {"name": "Коммуникационные", "categoryCode": "К", "color": {"red": 0.9, "green": 0.9, "blue": 0.9}},
    {"name": "Технические", "categoryCode": "Т", "color": {"red": 0.8, "green": 0.8, "blue": 0.8}},
]

# Project Info fields the template creates; the ТЭП tool fills the computed ones.
TEP_FIELDS = [
    "ТЭП.Площадь застройки, м²",
    "ТЭП.Площадь участка, м²",
    "ТЭП.Общая площадь помещений, м²",
    "ТЭП.Площадь жилых помещений, м²",
    "ТЭП.Этажность",
    "ТЭП.Строительный объём, м³",
]
TEP_TOTAL = "ТЭП.Общая площадь помещений, м²"
TEP_RESIDENTIAL = "ТЭП.Площадь жилых помещений, м²"
TEP_FLOORS = "ТЭП.Этажность"

EXPLICATION_COLUMNS = [
    ("number", "№ пом."),
    ("name", "Наименование помещения"),
    ("area", "Площадь, м²"),
    ("category", "Категория"),
    ("floor", "Этаж"),
]


# --------------------------------------------------------------------------- #
# Reading zones
# --------------------------------------------------------------------------- #
def _guid(value) -> str:
    return str((value or {}).get("guid") or "")


def collect_zones(client) -> dict:
    """Zones of the project with name, number, category, storey and quantities.

    ``client`` is the server's Archicad client (``run(name, params, tapir=True)``).
    """
    elements = (client.run("GetElementsByType", {"elementType": "Zone"}, tapir=True) or {}).get("elements", [])
    stories = (client.run("GetStories", {}, tapir=True) or {}).get("stories", [])
    if not elements:
        return {"zones": [], "stories": stories, "categories": {}}
    details = client.run("GetDetailsOfElements", {
        "elements": elements, "fields": ["elementId", "floorIndex", "details"],
    }, tapir=True) or {}
    quantities = client.run("GetQuantitiesOfElements", {"elements": elements}, tapir=True) or {}
    detail_rows = [entry for entry in details.get("detailsOfElements", []) if not entry.get("error")]
    quantity_rows = [entry for entry in quantities.get("quantitiesOfElements", [])
                     if not entry.get("error")]
    # Quantities come back in the order of the elements; a shorter list means some failed.
    quantity_by_guid = {}
    for element, quantity in zip(elements, quantity_rows, strict=False):
        quantity_by_guid[_guid(element.get("elementId"))] = quantity.get("quantities") or {}
    category_ids = sorted({_guid((entry.get("details") or {}).get("categoryAttributeId"))
                           for entry in detail_rows} - {""})
    categories = {}
    if category_ids:
        result = client.run("GetZoneCategories", {
            "attributeIds": [{"attributeId": {"guid": guid}} for guid in category_ids],
        }, tapir=True) or {}
        for item in result.get("zoneCategories", []):
            if not item.get("error"):
                categories[_guid(item.get("attributeId"))] = item
    floor_names = {story.get("index"): story.get("name") for story in stories}
    zones = []
    for entry in detail_rows:
        data = entry.get("details") or {}
        guid = _guid(entry.get("elementId"))
        category = categories.get(_guid(data.get("categoryAttributeId")), {})
        quantities_of_zone = quantity_by_guid.get(guid, {})
        floor_index = entry.get("floorIndex")
        zones.append({
            "guid": guid,
            "number": str(data.get("numberStr") or ""),
            "name": str(data.get("name") or ""),
            "category": category.get("name") or "",
            "categoryCode": category.get("categoryCode") or "",
            "floorIndex": floor_index,
            "floor": floor_names.get(floor_index, str(floor_index) if floor_index is not None else ""),
            "area": quantities_of_zone.get("area"),
            "netArea": quantities_of_zone.get("netArea"),
            "calculatedArea": quantities_of_zone.get("calculatedArea"),
            "volume": quantities_of_zone.get("volume"),
            "perimeter": quantities_of_zone.get("perimeter"),
        })
    zones.sort(key=lambda zone: (zone["floorIndex"] if zone["floorIndex"] is not None else 0,
                                 _number_key(zone["number"]), zone["name"]))
    return {"zones": zones, "stories": stories, "categories": categories}


def _number_key(number: str) -> tuple:
    digits = "".join(ch for ch in number if ch.isdigit())
    return (int(digits) if digits else 10 ** 9, number)


def explication(zones: list[dict], area: str = "area", floor: int | None = None) -> dict:
    """Rows and totals of the room schedule (экспликация помещений)."""
    if area not in AREA_KINDS:
        raise ValueError(f"Unknown area kind '{area}'. Choose from: {', '.join(AREA_KINDS)}")
    rows, by_category, by_floor = [], {}, {}
    for zone in zones:
        if floor is not None and zone.get("floorIndex") != floor:
            continue
        value = zone.get(area)
        value = round(float(value), 2) if isinstance(value, (int, float)) else None
        category = zone.get("category") or "Без категории"
        row = {"number": zone.get("number", ""), "name": zone.get("name", ""),
               "category": category, "floor": zone.get("floor", ""), "area": value}
        if zone.get("floorIndex") is not None:
            row["floorIndex"] = zone["floorIndex"]
        rows.append(row)
        for bucket, key in ((by_category, category), (by_floor, row["floor"])):
            bucket.setdefault(key, {"count": 0, "area": 0.0})
            bucket[key]["count"] += 1
            bucket[key]["area"] += value or 0.0
    total = round(sum(row["area"] or 0.0 for row in rows), 2)
    return {
        "rows": rows,
        "count": len(rows),
        "totalArea": total,
        "areaKind": area,
        "byCategory": {key: {"count": item["count"], "area": round(item["area"], 2)}
                       for key, item in sorted(by_category.items())},
        "byFloor": {str(key): {"count": item["count"], "area": round(item["area"], 2)}
                    for key, item in sorted(by_floor.items(), key=lambda pair: str(pair[0]))},
    }


def tep(zones: list[dict], groups: dict[str, list[str]] | None = None, area: str = "area") -> dict:
    """Технико-экономические показатели from zones: totals per category and per group.

    ``groups`` maps an indicator name to the zone categories it sums, LabPP-style:
    {"Площадь жилых помещений, м²": ["Жилые"]}. Category totals are always included.
    """
    schedule = explication(zones, area)
    indicators = {"Количество помещений": schedule["count"],
                  "Общая площадь помещений, м²": schedule["totalArea"]}
    for name, categories in (groups or {}).items():
        indicators[name] = round(sum(item["area"] for key, item in schedule["byCategory"].items()
                                     if key in categories), 2)
    floors = sorted({zone["floorIndex"] for zone in zones if zone.get("floorIndex") is not None})
    return {"indicators": indicators, "byCategory": schedule["byCategory"],
            "byFloor": schedule["byFloor"], "floorCount": len(floors), "areaKind": area}


# --------------------------------------------------------------------------- #
# Tables
# --------------------------------------------------------------------------- #
def _fmt(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip(".")
    return str(value)


def _fit(text: str, column_width: float, size: float) -> float:
    """Font size at which ``text`` fits a column: 0.56 em per character for DejaVu Sans."""
    if not text:
        return size
    return max(1.6, min(size, (column_width - 1.5) / (len(text) * 0.56)))


def table_svg(rows: list[dict], columns: list[tuple[str, str]], x: float, y: float, width: float,
              title: str = "", row_height: float = 5.5, max_rows: int | None = None) -> tuple[str, int]:
    """SVG of a bordered table; returns (svg, rows drawn)."""
    shown = rows if max_rows is None else rows[:max_rows]
    weights = [1.0 if key != "name" else 4.0 for key, _ in columns]
    total = sum(weights)
    widths = [width * weight / total for weight in weights]
    parts = []
    cursor = y
    if title:
        parts.append(gost._text(x, cursor + 4, title, 3.5, anchor="start"))
        cursor += 7
    header = cursor
    cursor += row_height
    for index, (_, label) in enumerate(columns):
        left = x + sum(widths[:index])
        parts.append(gost._text(left + widths[index] / 2, header + 3.8, label,
                                _fit(label, widths[index], 2.4)))
    for row in shown:
        cursor += row_height
        for index, (key, _) in enumerate(columns):
            left = x + sum(widths[:index])
            align = "end" if key == "area" else "middle"
            offset = widths[index] - 1 if align == "end" else widths[index] / 2
            text = _fmt(row.get(key))
            parts.append(gost._text(left + offset, cursor - 1.6, text,
                                    _fit(text, widths[index], 2.5), anchor=align))
    bottom = cursor
    lines = [f'<rect x="{x}" y="{header}" width="{width}" height="{bottom - header}" fill="none" '
             f'stroke="black" stroke-width="0.5"/>',
             f'<line x1="{x}" y1="{header + row_height}" x2="{x + width}" y2="{header + row_height}" '
             f'stroke="black" stroke-width="0.35"/>']
    offset = x
    for column_width in widths[:-1]:
        offset += column_width
        lines.append(f'<line x1="{offset}" y1="{header}" x2="{offset}" y2="{bottom}" '
                     f'stroke="black" stroke-width="0.35"/>')
    for number in range(1, len(shown)):
        line_y = header + row_height + number * row_height
        lines.append(f'<line x1="{x}" y1="{line_y}" x2="{x + width}" y2="{line_y}" '
                     f'stroke="black" stroke-width="0.2"/>')
    return "\n".join(parts + lines), len(shown)


def rows_per_page(sheet_format: str, orientation: str, columns_count: int = 5,
                  row_height: float = 5.5) -> int:
    width, height = gost.paper_size(sheet_format, orientation)
    block_h = gost.TITLE_BLOCKS["3"][1]
    available = height - gost.MARGIN - block_h - 20 - 10
    return max(1, int((available - row_height) // row_height))


def explication_pages(rows: list[dict], fields: dict | None = None, sheet_format: str = "A4",
                      orientation: str = "landscape", area: str = "area",
                      columns: list[tuple[str, str]] | None = None,
                      title: str = "Экспликация помещений") -> list[str]:
    """SVG pages of the schedule on GOST sheets; one page per ``rows_per_page`` rows.

    ``columns`` and ``title`` let another schedule (the finish schedule, for example) reuse the
    same pagination, frame and title block.
    """
    width, height = gost.paper_size(sheet_format, orientation)
    per_page = rows_per_page(sheet_format, orientation)
    columns = columns or [(key, AREA_KINDS[area] if key == "area" else label)
                          for key, label in EXPLICATION_COLUMNS]
    pages = []
    for start in range(0, max(len(rows), 1), per_page):
        chunk = rows[start:start + per_page]
        table, _ = table_svg(chunk, columns, gost.MARGIN_LEFT + 4, 22,
                             width - gost.MARGIN_LEFT - gost.MARGIN - 8, title=title, row_height=5.5)
        page_fields = dict(fields or {})
        page_fields.setdefault("name", title)
        if len(rows) > per_page:
            page_fields["name"] += f" (лист {start // per_page + 1})"
        pages.append(gost._svg(sheet_format, orientation, "3", page_fields, body=table))
    return pages


# --------------------------------------------------------------------------- #
# Surface quantities: what a finish schedule is made of
# --------------------------------------------------------------------------- #
FINISH_COLUMNS = [
    ("number", "№"),
    ("material", "Материал"),
    ("surface", "Поверхность"),
    ("area", "Площадь, м²"),
    ("elements", "Элементов"),
    ("types", "Типы элементов"),
]


def attribute_names(client, command: str, key: str) -> dict[str, str]:
    """``guid -> name`` for an attribute list command: GetSurfaces, GetBuildingMaterials."""
    answer = client.run(command, {}, tapir=True) or {}
    return {(item.get("attributeId") or {}).get("guid", ""): item.get("name", "")
            for item in answer.get(key, []) if isinstance(item, dict) and not item.get("error")}


def collect_surfaces(client, element_types=("Wall", "Slab", "Column", "Beam"), limit: int = 500,
                     subtract_coverings: bool = True, chunk: int = 100) -> dict:
    """Exposed surface areas of construction elements, per building material and surface.

    This is ``GetSurfaceQuantitiesOfElements``: Archicad subtracts the areas covered by other
    construction elements (a slab takes its footprint off the wall below it) unless
    ``subtract_coverings`` is false, which sends an empty ``coverElements`` list instead.

    Args:
        client: An Archicad client.
        element_types: Element types to read; walls and slabs carry most of the finish area.
        limit: Maximum number of elements read.
        subtract_coverings: Subtract areas covered by other construction elements.
        chunk: Elements per API call.

    Returns:
        ``elements`` (one row per element with its surfaces and area), ``types`` with the count
        per type, ``errors`` for elements Archicad refused, ``missing`` for elements without a
        3D body, and the number of surface and building material attributes seen.
    """
    surfaces = attribute_names(client, "GetSurfaces", "surfaces")
    materials = attribute_names(client, "GetBuildingMaterials", "buildingMaterials")
    elements: list[tuple[str, dict]] = []
    types: dict[str, int] = {}
    for element_type in element_types:
        found = (client.run("GetElementsByType", {"elementType": element_type}, tapir=True)
                 or {}).get("elements") or []
        types[element_type] = len(found)
        elements.extend((element_type, item) for item in found)
    elements = elements[:max(1, int(limit))]
    per_element: list[dict] = []
    errors: list[dict] = []
    missing: list[str] = []
    for start in range(0, len(elements), max(1, int(chunk))):
        batch = elements[start:start + max(1, int(chunk))]
        params: dict = {"elements": [{"elementId": item.get("elementId")}
                                      for _, item in batch]}
        if not subtract_coverings:
            params["coverElements"] = []
        answer = client.run("GetSurfaceQuantitiesOfElements", params, tapir=True) or {}
        reported = answer.get("surfaceQuantitiesOfElements") or []
        for (element_type, item), row in zip(batch, reported, strict=False):
            guid = (item.get("elementId") or {}).get("guid", "")
            if not isinstance(row, dict) or row.get("error"):
                error = (row or {}).get("error") or {}
                errors.append({"elementId": guid, "type": element_type,
                               "error": error.get("message", "no surface data")})
                continue
            rows = []
            for surface in row.get("surfaces") or []:
                material_guid = ((surface.get("buildingMaterialId") or {}).get("attributeId") or {}).get("guid", "")
                surface_guid = ((surface.get("surfaceId") or {}).get("attributeId") or {}).get("guid", "")
                rows.append({
                    "material": materials.get(material_guid, material_guid),
                    "surface": surfaces.get(surface_guid, surface_guid),
                    "area": round(float(surface.get("exposedArea") or 0.0), 4),
                })
            if not rows:
                missing.append(guid)
            per_element.append({"elementId": guid, "type": element_type, "surfaces": rows,
                                "area": round(sum(row["area"] for row in rows), 4)})
    return {"elements": per_element, "types": types, "errors": errors, "missing": missing,
            "surfaceAttributes": len(surfaces), "materialAttributes": len(materials)}


def finish_schedule(collected: dict) -> dict:
    """Aggregate the collected surfaces into a finish schedule: material × surface → area."""
    groups: dict[tuple[str, str], dict] = {}
    for element in collected.get("elements", []):
        for row in element.get("surfaces", []):
            key = (row.get("material") or "", row.get("surface") or "")
            group = groups.setdefault(key, {"area": 0.0, "elements": set(), "types": set()})
            group["area"] += row.get("area", 0.0)
            group["elements"].add(element.get("elementId", ""))
            group["types"].add(element.get("type", ""))
    rows = []
    for index, ((material, surface), group) in enumerate(
            sorted(groups.items(), key=lambda pair: (-pair[1]["area"], pair[0])), start=1):
        rows.append({
            "number": index,
            "material": material or "—",
            "surface": surface or "—",
            "area": round(group["area"], 2),
            "elements": len(group["elements"]),
            "types": ", ".join(sorted(group["types"])),
        })
    return {
        "title": "Ведомость отделки",
        "columns": FINISH_COLUMNS,
        "rows": rows,
        "totalArea": round(sum(row["area"] for row in rows), 2),
        "elementCount": len({element.get("elementId") for element in collected.get("elements", [])}),
        "note": ("Площади — открытые (не закрытые другими конструкциями) поверхности; "
                 "отделка по помещениям требует зон и их привязки к элементам."),
    }


# --------------------------------------------------------------------------- #
# Files
# --------------------------------------------------------------------------- #
def write_csv(rows: list[dict], path, columns: list[tuple[str, str]] | None = None) -> Path:
    columns = columns or EXPLICATION_COLUMNS
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow([label for _, label in columns])
        for row in rows:
            writer.writerow([_fmt(row.get(key)) for key, _ in columns])
    return target


def write_xlsx(rows: list[dict], path, columns: list[tuple[str, str]] | None = None,
               title: str = "Экспликация") -> Path:
    """A small XLSX (one sheet, inline strings) without an Excel library."""
    columns = columns or EXPLICATION_COLUMNS
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    def cell(reference: str, value) -> str:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return f'<c r="{reference}"><v>{value}</v></c>'
        text = _fmt(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        return f'<c r="{reference}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'

    def row_xml(number: int, values: list) -> str:
        cells = "".join(cell(f"{chr(65 + index)}{number}", value)
                        for index, value in enumerate(values) if value not in (None, ""))
        return f'<row r="{number}">{cells}</row>'

    sheet_rows = [row_xml(1, [title])] + [row_xml(2, [label for _, label in columns])]
    sheet_rows += [row_xml(3 + index, [row.get(key) for key, _ in columns])
                   for index, row in enumerate(rows)]
    sheet = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
             f'<sheetData>{"".join(sheet_rows)}</sheetData></worksheet>')
    workbook = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                f'<sheets><sheet name="{title}" sheetId="1" r:id="rId1"/></sheets></workbook>')
    types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
             '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
             '<Default Extension="xml" ContentType="application/xml"/>'
             '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
             '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
             '</Types>')
    root_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                 '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                 '</Relationships>')
    book_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                 '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                 '</Relationships>')
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", book_rels)
        archive.writestr("xl/worksheets/sheet1.xml", sheet)
    return target


def render(schedule: dict, output: str, path: str, fields: dict | None = None,
           sheet_format: str = "A4", orientation: str = "landscape", area: str = "area",
           columns: list[tuple[str, str]] | None = None,
           title: str = "Экспликация помещений") -> list[str]:
    """Write the schedule as csv, xlsx, svg, pdf, png or jpg; returns the files written.

    ``columns`` and ``title`` come from the schedule itself (see ``finish_schedule``); the
    explication keeps its own defaults.
    """
    columns = columns or schedule.get("columns")
    title = title if title != "Экспликация помещений" else schedule.get("title", title)
    stem = Path(path)
    if stem.suffix.lower() in (".csv", ".xlsx", ".svg", ".pdf", ".png", ".jpg", ".jpeg"):
        stem = stem.with_suffix("")
    stem.parent.mkdir(parents=True, exist_ok=True)
    if output == "csv":
        return [str(write_csv(schedule["rows"], stem.with_suffix(".csv"), columns))]
    if output == "xlsx":
        return [str(write_xlsx(schedule["rows"], stem.with_suffix(".xlsx"), columns, title))]
    pages = explication_pages(schedule["rows"], fields, sheet_format, orientation, area,
                              columns, title)
    from . import plan as plan_module

    files = []
    for index, svg in enumerate(pages):
        suffix = "" if len(pages) == 1 else f"-p{index + 1}"
        if output == "svg":
            target = stem.with_name(stem.name + suffix + ".svg")
            target.write_text(svg, encoding="utf-8")
        else:
            pdf = plan_module._pdf_bytes(svg)
            if output == "pdf":
                target = stem.with_name(stem.name + suffix + ".pdf")
                target.write_bytes(pdf)
            else:
                fmt = "jpg" if output in ("jpg", "jpeg") else "png"
                target = stem.with_name(stem.name + suffix + "." + fmt)
                image, _ = plan_module._image_bytes(pdf, dpi=200, fmt=fmt)
                target.write_bytes(image)
        files.append(str(target))
    return files
