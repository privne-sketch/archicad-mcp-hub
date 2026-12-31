"""GOST sheets: frame, title block (основная надпись) and a layout check.

Clean-room implementation from public standards: ГОСТ 2.301 (sheet formats),
ГОСТ 2.104 (frame margins), ГОСТ 21.101-97 / ГОСТ Р 21.101 (title block for
construction drawings). The plugin studied for this feature — Yervand-Design —
automates interiors, not GOST sheets, so none of this comes from its binary: the
module fills the gap that the analysis exposed.

The outer geometry (format, margins, 185×55 / 70×14 title block) is exact. The inner
graph layout of form 3 follows the standard but is a template: check the graphs
against the current edition of ГОСТ before issuing a document.
"""

from __future__ import annotations

import html
import os
import time
from pathlib import Path

FORMATS = {
    "A0": (841.0, 1189.0),
    "A1": (594.0, 841.0),
    "A2": (420.0, 594.0),
    "A3": (297.0, 420.0),
    "A4": (210.0, 297.0),
}
MARGIN_LEFT = 20.0
MARGIN = 5.0
TITLE_BLOCKS = {"3": (185.0, 55.0), "6": (70.0, 14.0)}

DEFAULT_FIELDS = {
    "designation": "",
    "name": "",
    "organization": "",
    "developedBy": "",
    "checkedBy": "",
    "approvedBy": "",
    "stage": "",
    "sheet": "",
    "sheets": "",
}

# Field boxes of the title block, in millimetres from its top-left corner.
FORM3_FIELDS = {
    "designation": (65.0, 0.0, 120.0, 25.0),
    "name": (65.0, 25.0, 120.0, 15.0),
    "organization": (65.0, 40.0, 70.0, 15.0),
    "stage": (135.0, 40.0, 15.0, 15.0),
    "sheet": (150.0, 40.0, 15.0, 15.0),
    "sheets": (165.0, 40.0, 20.0, 15.0),
    "developedBy": (25.0, 30.0, 20.0, 6.25),
    "checkedBy": (25.0, 36.25, 20.0, 6.25),
    "approvedBy": (25.0, 42.5, 20.0, 6.25),
}
FORM6_FIELDS = {
    "designation": (0.0, 0.0, 50.0, 14.0),
    "sheet": (50.0, 0.0, 10.0, 14.0),
    "sheets": (60.0, 0.0, 10.0, 14.0),
}
FIELD_MAPS = {"3": FORM3_FIELDS, "6": FORM6_FIELDS}

# Left part of form 3: the change table and the four signature rows.
CHANGE_HEADER = ["Изм.", "Кол.уч.", "Лист", "№ док.", "Подп.", "Дата"]
CHANGE_WIDTHS = [10.0, 15.0, 10.0, 10.0, 10.0, 10.0]
SIGNATURE_ROWS = ["Разработал", "Проверил", "Н. контр.", "Утвердил"]


def paper_size(sheet_format: str, orientation: str = "landscape") -> tuple[float, float]:
    """Sheet size in millimetres: (width, height)."""
    key = (sheet_format or "A3").upper()
    if key not in FORMATS:
        raise ValueError(f"Unknown format '{sheet_format}'. Choose from: {', '.join(FORMATS)}")
    width, height = FORMATS[key]
    # FORMATS stores the portrait size; landscape turns the sheet by 90 degrees.
    return (width, height) if orientation.lower().startswith("p") else (height, width)


def detect_format(width: float, height: float) -> str | None:
    """Name of a GOST format for a sheet size, in either orientation."""
    for name, (w, h) in FORMATS.items():
        if (abs(width - w) < 0.6 and abs(height - h) < 0.6) or \
           (abs(width - h) < 0.6 and abs(height - w) < 0.6):
            return name
    return None


def title_block(form: str = "3") -> dict:
    """Outer size and field boxes of a title block, in millimetres."""
    key = str(form)
    if key not in TITLE_BLOCKS:
        raise ValueError(f"Unknown title block form '{form}'. Choose from: {', '.join(TITLE_BLOCKS)}")
    width, height = TITLE_BLOCKS[key]
    return {
        "form": key,
        "width": width,
        "height": height,
        "fields": {name: {"x": x, "y": y, "w": w, "h": h}
                   for name, (x, y, w, h) in FIELD_MAPS[key].items()},
    }


def _text(x: float, y: float, value: str, size: float = 3.0, anchor: str = "middle",
          rotate: float | None = None) -> str:
    escape = html.escape(str(value), quote=True)
    transform = f' transform="rotate({rotate} {x} {y})"' if rotate else ""
    return (f'<text x="{x}" y="{y}" font-family="DejaVu Sans" '
            f'font-size="{size}" text-anchor="{anchor}"{transform}>{escape}</text>')


def _svg(sheet_format: str, orientation: str, form: str, fields: dict,
          body: str | None = None) -> str:
    width, height = paper_size(sheet_format, orientation)
    block_w, block_h = TITLE_BLOCKS[form]
    block_x, block_y = width - MARGIN - block_w, height - MARGIN - block_h
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}mm" height="{height}mm" '
        f'viewBox="0 0 {width} {height}">',
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="white"/>',
        f'<rect x="{MARGIN_LEFT}" y="{MARGIN}" width="{width - MARGIN_LEFT - MARGIN}" '
        f'height="{height - 2 * MARGIN}" fill="none" stroke="black" stroke-width="1"/>',
        # Дополнительная графа 26: обозначение документа в левом верхнем углу.
        f'<rect x="{MARGIN_LEFT}" y="{MARGIN}" width="70" height="14" fill="none" '
        f'stroke="black" stroke-width="0.35"/>',
        _text(MARGIN_LEFT + 35, MARGIN + 10, fields.get("designation", ""), 2.5, rotate=180),
        f'<rect x="{block_x}" y="{block_y}" width="{block_w}" height="{block_h}" '
        f'fill="none" stroke="black" stroke-width="1"/>',
    ]

    if form == "3":
        parts.append(f'<line x1="{block_x + 65}" y1="{block_y}" x2="{block_x + 65}" '
                     f'y2="{block_y + 55}" stroke="black" stroke-width="0.35"/>')
        parts.append(f'<line x1="{block_x + 65}" y1="{block_y + 25}" x2="{block_x + 185}" '
                     f'y2="{block_y + 25}" stroke="black" stroke-width="0.35"/>')
        parts.append(f'<line x1="{block_x + 65}" y1="{block_y + 40}" x2="{block_x + 185}" '
                     f'y2="{block_y + 40}" stroke="black" stroke-width="0.35"/>')
        for x in (135.0, 150.0, 165.0):
            parts.append(f'<line x1="{block_x + x}" y1="{block_y + 40}" x2="{block_x + x}" '
                         f'y2="{block_y + 55}" stroke="black" stroke-width="0.35"/>')
        # Таблица изменений: заголовок и пять строк по 5 мм.
        x = block_x
        for label, col_w in zip(CHANGE_HEADER, CHANGE_WIDTHS, strict=False):
            parts.append(_text(x + col_w / 2, block_y + 3.6, label, 2.2))
            parts.append(f'<line x1="{x + col_w}" y1="{block_y}" x2="{x + col_w}" '
                         f'y2="{block_y + 30}" stroke="black" stroke-width="0.35"/>')
            x += col_w
        for row in range(1, 6):
            y = block_y + row * 5
            parts.append(f'<line x1="{block_x}" y1="{y}" x2="{block_x + 65}" y2="{y}" '
                         f'stroke="black" stroke-width="0.35"/>')
        for index, label in enumerate(SIGNATURE_ROWS):
            y = block_y + 30 + index * 6.25
            parts.append(_text(block_x + 12.5, y + 4.2, label, 2.2))
            parts.append(f'<line x1="{block_x}" y1="{y}" x2="{block_x + 65}" y2="{y}" '
                         f'stroke="black" stroke-width="0.35"/>')
        parts.append(f'<line x1="{block_x + 25}" y1="{block_y + 30}" x2="{block_x + 25}" '
                     f'y2="{block_y + 55}" stroke="black" stroke-width="0.35"/>')
    else:
        parts.append(f'<line x1="{block_x + 50}" y1="{block_y}" x2="{block_x + 50}" '
                     f'y2="{block_y + 14}" stroke="black" stroke-width="0.35"/>')
        parts.append(f'<line x1="{block_x + 60}" y1="{block_y}" x2="{block_x + 60}" '
                     f'y2="{block_y + 14}" stroke="black" stroke-width="0.35"/>')

    for name, (x, y, w, h) in FIELD_MAPS[form].items():
        value = fields.get(name, "")
        if value:
            parts.append(_text(block_x + x + w / 2, block_y + y + h / 2 + 1.1, value,
                               2.5 if w < 30 else 3.5))
    if body:
        parts.append(body)
    parts.append("</svg>")
    return "\n".join(parts)


def _output_path(output: str, sheet_format: str, form: str, path: str) -> Path:
    if path:
        return Path(path)
    directory = Path(os.environ.get("ARCHICAD_MCP_GOST_DIR") or Path.cwd() / "gost")
    directory.mkdir(parents=True, exist_ok=True)
    ext = "jpg" if output in ("jpg", "jpeg") else output
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return directory / f"gost-form{form}-{sheet_format.lower()}-{stamp}.{ext}"


def render_sheet(sheet_format: str = "A3", orientation: str = "landscape", form: str = "3",
                 fields: dict | None = None, output: str = "svg", path: str = "",
                 body: str | None = None) -> dict:
    """Draw a GOST sheet and save it as SVG, PDF, PNG or JPG.

    ``body`` is optional SVG (a table, a drawing) drawn inside the frame above the stamp.
    """
    if output not in ("svg", "pdf", "png", "jpg", "jpeg"):
        raise ValueError(f"Unknown output '{output}'. Choose from: svg, pdf, png, jpg")
    data = {**DEFAULT_FIELDS, **(fields or {})}
    svg = _svg(sheet_format, orientation, form, data, body)
    target = _output_path(output, sheet_format, form, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if output == "svg":
        target.write_text(svg, encoding="utf-8")
    else:
        from . import plan as plan_module

        pdf = plan_module._pdf_bytes(svg)
        if output == "pdf":
            target.write_bytes(pdf)
        else:
            image, size = plan_module._image_bytes(pdf, dpi=200,
                                                   fmt="jpg" if output in ("jpg", "jpeg") else "png")
            target.write_bytes(image)
    width, height = paper_size(sheet_format, orientation)
    return {
        "path": str(target),
        "format": sheet_format.upper(),
        "orientation": "portrait" if height > width else "landscape",
        "sizeMm": [width, height],
        "titleBlock": title_block(form),
        "fields": data,
        "note": "Outer geometry follows ГОСТ 2.301/2.104 and ГОСТ 21.101. Check the inner "
                "graphs of form 3 against the current edition before issuing the document.",
    }


def check_layout(settings: dict) -> dict:
    """Compare layout settings from ``GetLayoutSettings`` with GOST margins and formats."""
    problems: list[dict] = []
    layouts: list[dict] = []
    for item in (settings or {}).get("layoutSettings", []):
        name = item.get("layoutName") or ""
        width = item.get("horizontalSize") or 0
        height = item.get("verticalSize") or 0
        margins = {key: item.get(key) for key in
                   ("leftMargin", "rightMargin", "topMargin", "bottomMargin")}
        issues: list[str] = []
        sheet_format = detect_format(float(width), float(height))
        if sheet_format is None:
            issues.append(f"формат {width:g}×{height:g} мм не входит в ряд А0–А4")
        if abs(float(margins["leftMargin"] or 0) - MARGIN_LEFT) > 0.6:
            issues.append(f"левое поле {margins['leftMargin']:g} мм, по ГОСТ {MARGIN_LEFT:g}")
        for side, label in (("rightMargin", "правое поле"), ("topMargin", "верхнее поле"),
                            ("bottomMargin", "нижнее поле")):
            if abs(float(margins[side] or 0) - MARGIN) > 0.6:
                issues.append(f"{label} {margins[side]:g} мм, по ГОСТ {MARGIN:g}")
        layouts.append({"name": name, "format": sheet_format, "sizeMm": [width, height],
                        "margins": margins, "issues": issues})
        problems.extend({"layout": name, "issue": issue} for issue in issues)
    return {"ok": not problems, "layouts": layouts, "problems": problems}
