"""Route a task to the cheapest reliable mechanism: tool, command sequence, script, menu or desktop.

The user speaks or types a task ("построй стены комнаты 5 на 4 метра"); the agent must not
guess how to do it. The router makes that decision deterministic and cheap: one call parses the
request (Russian or English), collects candidates from the curated tools, the command catalogue,
the script index and the native menu, scores them by coverage, reliability and cost, and returns a
plan with the exact arguments of every step. Computer vision (desktop tools) is the fallback: it
costs the most tokens and is the least reliable, but it reaches what the API cannot.

Cost model (model round trips and tokens per step, roughly):

===============  =====  =======  ===========
mechanism        calls  tokens   reliability
===============  =====  =======  ===========
tool             1      400      0.95
command batch    1      2000     0.95  (schema lookup + filling params; N Archicad calls in one run_plan)
script           1      700      0.90
menu action      1      300      0.90
desktop (vision) 3+     4800     0.60  (every screenshot is an image)
===============  =====  =======  ===========

score = coverage x reliability / (tokens / 400); the highest score wins, ties prefer the
mechanism higher in the table.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

COST = {
    "tool": {"calls": 1, "tokens": 400, "reliability": 0.95, "rank": 0},
    "commands": {"calls": 1, "tokens": 2000, "reliability": 0.95, "rank": 1},
    "script": {"calls": 1, "tokens": 700, "reliability": 0.90, "rank": 2},
    "menu": {"calls": 1, "tokens": 300, "reliability": 0.90, "rank": 3},
    "desktop": {"calls": 3, "tokens": 4800, "reliability": 0.60, "rank": 4},
    "clarify": {"calls": 1, "tokens": 200, "reliability": 1.00, "rank": 5},
}
_COST_RANKS = {"tool": 0, "commands": 1, "script": 2, "menu": 3, "clarify": 4, "desktop": 5}

# Canonical action -> (Russian stems, English words). The earliest hit in the text wins.
ACTION_LEXICON = {
    "undo": (("отмен",), ("undo",)),
    "delete": (("удали", "убери", "снеси", "уничтож"), ("delete", "remove", "erase")),
    "copy": (("скопируй", "копируй", "продублируй"), ("copy", "duplicate")),
    "move": (("передвинь", "перемести", "сдвинь", "сдвинуть", "подвинь"), ("move", "shift")),
    "dimension": (("размер", "проставь размер", "проставь размер"), ("dimension", "measure")),
    "elevation": (("развёртк", "развертк", "разверни стены"), ("elevation", "unfold")),
    "schedule": (("экспликац", "ведомост", "спецификац", "посчитай", "подсчитай", "тэп",
                  "площадь", "площади", "сколько метров"), ("schedule", "explication", "quantity",
                                                          "quantities", "count", "area", "total")),
    "export": (("экспорт", "выгрузи", "сохрани как", "конвертируй", "в dwg", "в ifc", "в pdf"),
               ("export", "save as", "convert", "to dwg", "to ifc", "to pdf")),
    "publish": (("опубликуй", "печатай", "печать", "pdf"), ("publish", "print")),
    "template": (("шаблон", "оформи", "рамк", "штамп", "основн", "по госту", "по гост "), ("template", "gost", "title block")),
    "help": (("что умеешь", "умеешь", "помощь", "какие команды", "список инструментов", "как пользоваться"),
             ("what can you do", "help", "list commands", "list tools")),
    "modify": (("измени", "установи", "задай", "поменяй", "настрой", "поверни", "отзеркаль",
                "пронумеруй", "номер"), ("set ", "change", "modify", "rotate", "mirror", "renumber",
                                         "number")),
    "read": (("покажи", "список", "найди", "сколько", "какие", "состояние", "проверь", "проанализируй",
              "разбери", "что умеешь", "что открыто"), ("list", "show", "find", "how many", "status",
                                                        "check", "analyse", "analyze")),
    "view": (("открой", "перейди", "включи вид", "покажи 3d", "3d вид", "крупнее", "мельче"),
             ("open", "go to", "show 3d", "zoom")),
    "create": (("создай", "создать", "построй", "построить", "добавь", "добавить", "нарисуй", "размести",
                "поставь"), ("create", "build", "add", "draw", "place")),
}

OBJECT_LEXICON = {
    "wall": (("стен", "перегородк"), ("wall", "partition")),
    "slab": (("перекрыти", "плиту", "плиты", "плит "), ("slab",)),
    "column": (("колонн", "столб"), ("column",)),
    "beam": (("балк", "ригел"), ("beam",)),
    "door": (("двер",), ("door",)),
    "window": (("окн",), ("window",)),
    "zone": (("помещен", "комнат", "зон"), ("zone", "room")),
    "dimension": (("размер",), ("dimension",)),
    "label": (("маркер", "надпис", "текст"), ("label", "text")),
    "layout": (("лист", "макет", "чертёж", "чертеж", "титул"), ("layout", "sheet", "title block")),
    "story": (("этаж",), ("story", "floor", "storey")),
    "stair": (("лестниц", "ступен"), ("stair", "step")),
    "railing": (("ограждени", "перил"), ("railing",)),
    "roof": (("крыш", "кровл"), ("roof",)),
    "curtainwall": (("витраж", "навесн"), ("curtain",)),
    "elevation": (("фасад", "разрез"), ("elevation", "section")),
    "object": (("объект", "мебел", "сантехник", "розетк", "выключател", "светильник", "ламп"),
               ("object", "lamp", "socket", "switch")),
    "plan": (("план", "плане", "плана"), ("plan",)),
    "project": (("проект", "файл", "модель"), ("project", "file", "model")),
}

# Things the API cannot do; the desktop path is then the only honest answer.
UI_WORDS = ("диалог", "настройк", "опции", "options", "палитр", "галочк", "checkbox", "кнопк",
            "меню ", "file >", "edit >", "view >", "design >", "options >", "выбери в списке",
            "перетащи", "drag ", "курсор", "мыш", "кликни", "нажми ")

# Curated tools: name -> (actions, objects or None for any, argument builder or None)
TOOLS: dict[str, tuple[set[str], set[str] | None]] = {
    "archicad_create_walls": ({"create"}, {"wall"}),
    "archicad_create_columns": ({"create"}, {"column"}),
    "archicad_create_slabs": ({"create"}, {"slab"}),
    "archicad_move_elements": ({"move", "copy"}, None),
    "archicad_delete_elements": ({"delete"}, None),
    "archicad_set_element_ids": ({"modify"}, None),
    "archicad_undo": ({"undo"}, None),
    "archicad_list_elements": ({"read"}, None),
    "archicad_quantities": ({"read", "schedule"}, None),
    "archicad_check_model": ({"read"}, None),
    "archicad_model_summary": ({"read"}, {"project"}),
    "archicad_export_ifc": ({"export"}, None),
    "archicad_status": ({"help"}, None),
    "archicad_search_commands": ({"help"}, None),
    "archicad_publish": ({"publish", "export"}, None),
    "archicad_plan_read": ({"read"}, {"plan", "zone", "wall"}),
    "archicad_explication": ({"schedule", "read"}, {"zone"}),
    "archicad_tep": ({"schedule", "read"}, None),
    "archicad_surface_quantities": ({"read", "schedule"}, {"wall", "slab", "column", "beam"}),
    "archicad_finish_schedule": ({"schedule", "read"}, {"wall", "slab", "zone"}),
    "archicad_gost_sheet": ({"template", "publish", "create"}, {"layout"}),
    "archicad_gost_template": ({"template"}, None),
    "archicad_gost_check_layout": ({"read"}, {"layout"}),
    "archicad_room_elevations": ({"elevation"}, {"wall", "zone", "elevation"}),
    # None in the action set: a question about a documentation set often has no verb
    # («а что должно быть в дизайн-проекте?»), and the skills are the answer to it.
    "archicad_tv_stream": ({"create", "template", "publish", None}, {"layout", "project"}),
    "archicad_tv_project": ({"create", "template", None}, {"layout", "project"}),
    "archicad_tv_status": ({"read", "help", None}, {"layout", "project"}),
    "archicad_tv_remote": ({"read", None}, {"layout", "project"}),
    "archicad_object_add": ({"create", "add", None}, None),
    "archicad_voice_microphone": ({"read", "modify", "help", None}, None),
    "archicad_voice_handsfree": ({"modify", None}, None),
    "archicad_drafting_layer": ({"create", "template", None}, {"layout"}),
    "archicad_collision_check": ({"read"}, {"layout"}),
    "archicad_skills_list": ({"read", "help", None}, None),
    "archicad_skill_read": ({"read", None}, None),
    "archicad_skill_audit": ({"read"}, None),
}

# Words that make a tool the better match when several cover the task equally.
TOOL_HINTS = {
    "archicad_explication": ("экспликац", "explication", "ведомост помещений"),
    "archicad_tep": ("тэп", "показател", "индикатор", "indicators", "площадь здания"),
    "archicad_quantities": ("объём", "объем", "объёму", "объему", "длин", "volume", "length", "метраж"),
    "archicad_list_elements": ("список", "перечисл"),  # "какие" is the skills' word, see below
    "archicad_plan_read": ("план", "разбери план"),
    "archicad_gost_sheet": ("рамк", "штамп", "основную надпись", "основной надписи", "лист", "title block"),
    "archicad_publish": ("publisher", "набор", "публикац"),
    "archicad_skills_list": ("скил", "skills", "какие листы", "какие документы", "состав проекта",
                             "состав комплекта", "комплектност", "дизайн-проект", "дизайн проект",
                             "документац", "записк", "рабочие чертежи", "должен состоять"),
    "archicad_skill_read": ("скил", "skill", "прочитай навык", "расскажи про "),
    "archicad_skill_audit": ("аудит", "проверь комплект", "чего не хватает", "полнота", "полнот"),
    "archicad_drafting_layer": ("оформи чертёж", "оформи лист", "на отдельном листе", "оформлени",
                                "свой слой", "слой для листа", "штриховк", "маркировк"),
    "archicad_tv_stream": ("на телевизор", "на тв ", "на тв,", "проекц", "поток на", "big screen"),
    "archicad_tv_project": ("miracast", "беспроводной дисплей", "дублировать экран",
                            "wireless display", "второй экран", "расширить экран"),
    "archicad_tv_remote": ("пульт", "remote", "стрелк"),
    "archicad_tv_status": ("телевизор", "ip телевизора", "какой телевизор", "tv status",
                           "где телевизор", "настроить телевизор"),
    "archicad_surface_quantities": ("площадь поверхност", "площади поверхност", "площадь стен",
                                    "площадь отделки", "поверхностей стен", "квадратуру"),
    "archicad_finish_schedule": ("ведомость отделки", "отделк", "спецификац отделоч",
                                 "материал", "finish schedule"),
    "archicad_object_add": ("добавь объект", "добавь модель", "поставь объект", "поставь модель",
                            "готовый объект", "готовую модель", "объект в проект", "модель в проект",
                            "мебель", "декор", "кресло", "стул", "диван", "кровать", "торшер",
                            "вазу", "ваз", "скульпт", "3d модель", "3d-модель", "скачай модель"),
    "archicad_voice_microphone": ("микрофон", "microphone", "dji", "mic mini", "аудиовход",
                                  "устройство запис", "внешний микрофон", "беспроводной микрофон",
                                  "уровень микрофона", "какой микрофон", "не слышит"),
    "archicad_voice_handsfree": ("без рук", "безрукав", "без-рук", "hands-free", "handsfree",
                                 "hands free", "слушай постоянно", "слушай комнату",
                                 "непрерывно слуша", "говори в микрофон", "включи микрофон"),
    "archicad_collision_check": ("коллизи", "наложени", "пересечени", "проверь чертёж",
                                 "проверь оформление", "не должны накладываться"),
}

OBJECT_WORDS = {  # canonical object -> words of a CamelCase command name
    "wall": ("wall", "walls", "partition"), "slab": ("slab", "slabs"), "column": ("column", "columns"),
    "beam": ("beam", "beams"), "door": ("door", "doors"), "window": ("window", "windows"),
    "zone": ("zone", "zones", "room"), "dimension": ("dimension", "dimensions"), "label": ("label", "text"),
    "layout": ("layout", "sheet"), "story": ("story", "storey"), "stair": ("stair", "stairs"),
    "railing": ("railing", "railings"), "roof": ("roof", "roofs"), "curtainwall": ("curtain",),
    "elevation": ("elevation", "section"), "object": ("object", "lamp"), "plan": ("plan",),
    "project": ("project",),
}


def _name_words(name: str) -> set[str]:
    """Words of a CamelCase command name: CreateCurtainWalls -> {create, curtain, walls}."""
    return {word.lower() for word in re.findall(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+", name)}


def _object_hit(name: str, objects: list[str]) -> bool:
    words = _name_words(name)
    return any(word in words for obj in objects for word in OBJECT_WORDS.get(obj, (obj,)))


# Verbs a command name must start with for an action (Archicad names lead with the verb).
COMMAND_VERBS = {
    "create": ("create", "add", "place", "build"),
    "delete": ("delete", "remove"),
    "move": ("move", "drag", "rotate", "mirror"),
    "copy": ("copy", "duplicate"),
    "modify": ("set", "modify", "change", "rename", "renumber", "update"),
    "read": ("get", "list", "find", "is", "has", "check", "count", "calculate", "query", "search"),
    "export": ("export", "save", "ifc"),
    "publish": ("publish", "print", "save"),
    "dimension": ("create", "modify", "recreate"),
    "elevation": ("create", "set", "get"),
    "schedule": ("get", "create", "calculate"),
    "template": ("create", "set"),
    "view": ("set", "show", "switch", "zoom"),
    "undo": ("undo",),
}

MENU_WORDS = {  # action -> titles looked for in the native menu, the most typical first
    "undo": ("undo",),
    "publish": ("publish", "print"),
    "export": ("save as", "export"),
    "view": ("show all in 3d", "fit in window", "floor plan", "show all", "storey", "story"),
    "modify": ("project preferences", "attributes"),
}

ORDINALS = {"перв": 1, "втор": 2, "трет": 3, "четвёрт": 4, "четверт": 4, "пят": 5, "шест": 6,
            "седьм": 7, "восьм": 8, "девят": 9, "десят": 10}
COUNT_WORDS = {"стен": "wall", "колонн": "column", "столб": "column", "плит": "slab", "двер": "door",
               "окн": "window", "балок": "beam", "помещен": "zone", "комнат": "zone", "размер": "dimension"}


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
@dataclass
class Task:
    text: str
    language: str = "ru"
    action: str | None = None
    objects: list[str] = field(default_factory=list)
    container: str | None = None
    numbers: list[float] = field(default_factory=list)
    dimensions: list[float] = field(default_factory=list)
    floor: int | None = None
    count: int | None = None
    ui_only: bool = False
    sheet_format: str | None = None

    def english_query(self) -> str:
        """English words for the catalogue and the script index (both are English)."""
        parts = [self.action or "", " ".join(self.objects)]
        if self.action == "read" and not self.objects:
            parts = ["get project"]
        return " ".join(parts).strip() or self.text


def _first_hit(text: str, words: tuple[str, ...]) -> tuple[int, int]:
    """(position, -length) of the best hit: the earliest word, the longer one on a tie."""
    hits = [(text.find(word), -len(word)) for word in words if word in text]
    return min(hits) if hits else (10 ** 9, 0)


def parse(text: str) -> Task:
    raw = (text or "").strip()
    lower = raw.lower().replace("х", "x").replace("×", "x")
    task = Task(text=raw)
    task.language = "ru" if re.search(r"[а-яё]", lower) else "en"
    task.numbers = [float(item.replace(",", ".")) for item in re.findall(r"\d+(?:[.,]\d+)?", lower)]
    for match in re.finditer(r"(\d+(?:[.,]\d+)?)\s*(?:x|\*|на|by)\s*(\d+(?:[.,]\d+)?)", lower):
        task.dimensions = [float(match.group(1).replace(",", ".")), float(match.group(2).replace(",", "."))]
        break
    match = re.search(r"(?:этаж|эт\.|floor|storey|story)\s*(?:№\s*)?(\d+)", lower) or \
        re.search(r"(\d+)-(?:й|ый|ой|м|я)?\s*(?:этаж|эт\.)", lower)
    if match:
        task.floor = max(0, int(match.group(1)) - 1)
    else:
        for stem, number in ORDINALS.items():
            if re.search(stem + r"\w*\s*(этаж|floor|storey)", lower):
                task.floor = number - 1
                break
    match = re.search(r"(\d+)\s+(стен|колонн|столб|плит|двер|окн|балок|помещен|комнат|размер|walls?|columns?|"
                      r"slabs?|doors?|windows?|beams?|rooms?|zones?|dimensions?|steps?)\b", lower)
    if match:
        task.count = int(match.group(1))
    match = re.search(r"\bа\s*([0-4])\b", lower)
    if match:
        task.sheet_format = f"A{match.group(1)}"
    best_action, best_hit = None, (10 ** 9, 0)
    for action, (ru, en) in ACTION_LEXICON.items():
        hit = min(_first_hit(lower, ru), _first_hit(lower, en))
        if hit[0] < 10 ** 9 and hit < best_hit:
            best_action, best_hit = action, hit
    task.action = best_action
    for name, (ru, en) in OBJECT_LEXICON.items():
        if _first_hit(lower, ru)[0] < 10 ** 9 or _first_hit(lower, en)[0] < 10 ** 9:
            task.objects.append(name)
    if "wall" in task.objects and "zone" in task.objects:
        # "стены комнаты 5 на 4": the room is the container, the wall is what is created.
        task.objects.remove("zone")
        task.container = "zone"
    if "dimension" in task.objects and task.action in ("create", "modify", None):
        task.action = "dimension"  # "поставь размеры на стены" measures, it does not build
    if "этаж" in lower and "story" not in task.objects and task.action in (None, "read"):
        task.objects.append("story")
    task.ui_only = any(word in lower for word in UI_WORDS)
    return task


# --------------------------------------------------------------------------- #
# Candidates
# --------------------------------------------------------------------------- #
def _score(path: str, coverage: float) -> float:
    cost = COST[path]
    return round(coverage * cost["reliability"] / (cost["tokens"] / 400.0), 3)


def _tool_step(name: str, task: Task) -> dict:
    return {"tool": name, "arguments": arguments_for(name, task)}


def arguments_for(name: str, task: Task) -> dict:
    """Best-effort arguments for a curated tool from the parsed task."""
    width, depth = (task.dimensions + [None, None])[:2]
    if name == "archicad_create_walls" and width and depth:
        corners = [(0.0, 0.0), (width, 0.0), (width, depth), (0.0, depth), (0.0, 0.0)]
        return {"walls": [{"begCoordinate": {"x": a, "y": b, "z": 0}, "endCoordinate": {"x": c, "y": d, "z": 0},
                           "height": 3.0} for (a, b), (c, d) in zip(corners, corners[1:], strict=False)]}
    if name == "archicad_room_elevations" and width and depth:
        points = [[0.0, 0.0], [width, 0.0], [width, depth], [0.0, depth], [0.0, 0.0]]
        return {"rooms": [{"points": points}]}
    if name == "archicad_explication":
        return {"floor": task.floor} if task.floor is not None else {}
    if name == "archicad_gost_sheet":
        return {"sheet_format": task.sheet_format or "A3"}
    if name == "archicad_gost_template":
        return {"sheets": [task.sheet_format]} if task.sheet_format else {}
    if name == "archicad_list_elements":
        types = {"wall": "Wall", "slab": "Slab", "column": "Column", "beam": "Beam", "door": "Door",
                 "window": "Window", "zone": "Zone", "dimension": "Dimension", "label": "Label"}
        for obj in task.objects:
            if obj in types:
                return {"element_type": types[obj]}
        return {}
    if name in ("archicad_create_columns", "archicad_create_slabs", "archicad_move_elements",
                "archicad_delete_elements", "archicad_set_element_ids"):
        return {}
    return {}


def _needs_input(name: str, task: Task) -> list[str]:
    if name == "archicad_create_walls" and not task.dimensions:
        return [" размеры или координаты стен (например, «5 на 4 метра» или точки)"]
    if name == "archicad_room_elevations" and not task.dimensions:
        return [" углы помещения (точки в метрах)"]
    if name == "archicad_create_columns":
        return [" точки размещения колонн, сечение и высоту"]
    if name == "archicad_create_slabs":
        return [" контур перекрытия (полигон в метрах)"]
    if name in ("archicad_move_elements", "archicad_delete_elements", "archicad_set_element_ids"):
        return [" какие элементы (GUID, ID или тип с фильтром)"]
    if name == "archicad_publish":
        return [" имя publisher-набора (набора публикации)"]
    if name == "archicad_export_ifc":
        return [" путь файла"]
    if name == "archicad_skill_read":
        return [" имя навыка: ar-working-drawings, project-documentation, explanatory-note, "
                "interior-design-project"]
    return []


def route(text: str, *, catalog_search=None, scripts_find=None, menu_search=None,
          desktop_enabled=None, limit: int = 3) -> dict:
    """Plan the cheapest reliable way to do ``text``.

    ``catalog_search(query, limit)``, ``scripts_find(query, limit)``, ``menu_search(query)``
    and ``desktop_enabled()`` are injected so the router can be tested without Archicad;
    the server passes its own catalogue, script index, menu index and desktop module.
    """
    task = parse(text)
    candidates: list[dict] = []
    lower = text.lower()
    english = task.english_query()

    for name, (actions, objects) in TOOLS.items():
        if task.action not in actions:
            continue
        if not objects:
            coverage = 1.0
        elif objects == {"project"}:
            coverage = 1.0 if not task.objects or "project" in task.objects else 0.0
        elif (objects == {"zone"} or name == "archicad_finish_schedule") and not task.objects:
            coverage = 1.0  # "сделай экспликацию/ведомость отделки": the schedule is the task
        else:
            coverage = 1.0 if any(obj in objects for obj in task.objects) else 0.0
        if name == "archicad_export_ifc" and "ifc" not in lower:
            coverage = 0.0
        if name.startswith("archicad_tv_"):
            # The TV is named in the request, not parsed out of it: «выведи на телевизор».
            if ({"layout", "project"} & set(task.objects)
                    or any(word in lower for word in TOOL_HINTS[name])):
                coverage = max(coverage, 1.0)
            else:
                coverage = 0.0
        if name == "archicad_object_add":
            # A ready model is named in the request, not parsed out of it: «поставь кресло».
            # Without a hint the tool must not take «поставь размеры» or «поставь дверь».
            coverage = 1.0 if any(word in lower for word in TOOL_HINTS[name]) else 0.0
        if name.startswith("archicad_voice_"):
            # The microphone is named in the request, not parsed out of it: «включи без рук».
            coverage = 1.0 if any(word in lower for word in TOOL_HINTS[name]) else 0.0
            if name == "archicad_voice_microphone" and any(
                    word in lower for word in TOOL_HINTS["archicad_voice_handsfree"]):
                coverage = 0.4  # «включи микрофон без рук» is the switch, not the device list
        if name == "archicad_gost_sheet" and "plan" in task.objects:
            coverage *= 0.6  # a named drawing needs its content drafted, not just the frame
        if name == "archicad_drafting_layer" and not (
                "layout" in task.objects
                or any(word in lower for word in TOOL_HINTS[name])):
            coverage = 0.0  # drafting a sheet needs a sheet in the request
        if name.startswith("archicad_skill") and not (
                {"layout", "project"} & set(task.objects)
                or any(word in lower for word in TOOL_HINTS[name])):
            coverage = 0.0  # "сделай красиво" is a clarify, not a documentation question
        if coverage:
            hinted = any(word in lower for word in TOOL_HINTS.get(name, ()))
            specific = 0.2 if (objects and len(objects) <= 2 and "project" not in objects and task.objects
                               and any(obj in objects for obj in task.objects)) else 0
            candidates.append({"path": "tool", "score": _score("tool", coverage) + (0.5 if hinted else 0) + specific,
                               "coverage": coverage, "steps": [_tool_step(name, task)],
                               "needsInput": _needs_input(name, task), "name": name})
    # Read tasks are answered by the curated tools; the catalogue search is skipped for them.
    skip_catalog = task.ui_only or (task.action in ("read", "schedule")
                                    and any(c["path"] == "tool" for c in candidates))

    if catalog_search and not skip_catalog:
        verbs = COMMAND_VERBS.get(task.action or "", ())
        found = []
        for command in catalog_search(english, limit=8):
            low = command.name.lower()
            if verbs and not low.startswith(verbs):
                continue
            object_hit = _object_hit(command.name, task.objects)
            coverage = 1.0 if (object_hit or not task.objects) else 0.7
            words = _name_words(command.name)
            if {"angle", "radial", "level"} & words and not ({"angle", "radial", "level"} & set(lower.split())):
                coverage -= 0.3  # "dimension the walls" is linear; angle/radial/level dims are special cases
            if task.action == "create" and "wallthickness" in command.name.lower():
                coverage -= 0.3
            found.append((coverage, command))
        found.sort(key=lambda pair: (-pair[0], len(pair[1].name), pair[1].name))  # CreateZones before CreateZoneCategories
        if found:
            coverage, command = found[0]
            candidates.append({"path": "commands", "score": _score("commands", coverage), "coverage": coverage,
                               "steps": [{"command": command.name, "params": {},
                                          "hint": "Fill params from archicad_get_command_schema, then run the plan."}],
                               "name": command.name,
                               "more": [c.name for _, c in found[1:limit]]})

    if scripts_find and not task.ui_only:
        scripts = scripts_find(english, limit=5)
        if scripts:
            summary = scripts[0].get("summary", "").lower() + " " + scripts[0].get("name", "").lower()
            hits = sum(1 for obj in task.objects
                       if any(word in summary for word in OBJECT_WORDS.get(obj, (obj,))))
            action_hit = any(word in summary for word in ACTION_LEXICON.get(task.action or "", ((), ()))[1])
            if hits and hits == len(task.objects) and action_hit:
                coverage = 1.0
            elif hits and hits == len(task.objects) and (action_hit or task.action in (None, "read", "schedule")):
                coverage = 0.8
            elif hits and action_hit:
                coverage = 0.5
            elif hits or (action_hit and not task.objects):
                coverage = 0.3
            else:
                coverage = 0.0  # the index lists a source's scripts when nothing matches: ignore them
            if coverage:
                candidates.append({"path": "script", "score": _score("script", coverage), "coverage": coverage,
                                   "steps": [{"script": scripts[0]["id"]}],
                                   "name": scripts[0].get("name"),
                                   "more": [s["id"] for s in scripts[1:limit]]})

    if menu_search and task.action in MENU_WORDS and not task.ui_only:
        for word in MENU_WORDS[task.action]:
            actions = (menu_search(word) or {}).get("actions") or []
            if actions:
                candidates.append({"path": "menu", "score": _score("menu", 0.7), "coverage": 0.7,
                                   "steps": [{"menu_action": actions[0]["id"], "title": actions[0]["title"]}],
                                   "name": actions[0]["title"]})
                break

    vision_available = desktop_enabled() if desktop_enabled else False
    if vision_available:
        coverage = 1.0 if (task.ui_only or not candidates) else 0.5
        candidates.append({"path": "desktop", "score": _score("desktop", coverage), "coverage": coverage,
                           "steps": [{"desktop": "screenshot"}, {"desktop": "click/type/hotkey",
                                                                   "hint": "Look at the screenshot, then act step by step."}],
                           "name": "computer vision"})
    elif task.ui_only:
        candidates.append({"path": "desktop", "score": 0.0, "coverage": 0.0,
                           "steps": [{"desktop": "screenshot"}],
                           "name": "computer vision (not enabled: set ARCHICAD_MCP_DESKTOP=1)"})

    if task.action is None and not task.objects and not task.ui_only:
        candidates.append({"path": "clarify", "score": 0.0, "coverage": 0.0,
                           "steps": [{"ask": "Уточните задачу: что сделать и с какими элементами?"}],
                           "name": "clarify", "needsInput": [" задачу понятнее: действие + элемент + параметры"]})
    if not candidates:  # a parsed task no path covers: ask instead of failing
        candidates.append({"path": "clarify", "score": 0.0, "coverage": 0.0,
                           "steps": [{"ask": "Уточните задачу: что сделать и с какими элементами?"}],
                           "name": "clarify",
                           "needsInput": [" задачу понятнее: действие + элемент + параметры"]})
    candidates.sort(key=lambda item: (-item["score"], _COST_RANKS[item["path"]]))
    best = candidates[0]
    cost = COST[best["path"]]
    plan = {
        "task": text,
        "parsed": {key: value for key, value in asdict(task).items() if key != "text"},
        "path": best["path"],
        "name": best["name"],
        "score": best["score"],
        "coverage": best["coverage"],
        "reason": _reason(best, task),
        "steps": best["steps"],
        "needsInput": best.get("needsInput", []),
        "cost": {"modelCalls": cost["calls"], "archicadCalls": len(best["steps"]) if best["path"] == "commands" else 1,
                 "estTokens": cost["tokens"], "reliability": cost["reliability"]},
        "executeWith": {"tool": "archicad_run_plan", "commands": "archicad_run_plan",
                        "script": "archicad_script_run", "menu": "archicad_run_menu_action",
                        "desktop": "desktop_screenshot, desktop_click, desktop_type_text",
                        "clarify": "archicad_voice_ask (or ask in chat)"}.get(best["path"]),
        "alternatives": [{**{key: item[key] for key in ("path", "name", "score", "coverage")},
                          "why": _why_not(item, best)} for item in candidates[1:limit]],
        "note": None,
    }
    if best["path"] == "desktop" and vision_available and not task.ui_only:
        plan["note"] = "Chosen because nothing in the API covers the task; prefer a command if one appears."
    if task.floor is not None and best["path"] in ("tool", "commands") and task.action == "create":
        plan["note"] = (plan["note"] or "") + f" Switch to storey {task.floor + 1} before creating elements."
    return plan


def _reason(candidate: dict, task: Task) -> str:
    path = candidate["path"]
    if path == "tool":
        return f"One call to {candidate['name']} does the whole task deterministically: the cheapest reliable path."
    if path == "commands":
        return f"Command {candidate['name']} covers the task in one batched call (archicad_run_plan)."
    if path == "script":
        return f"Ready script '{candidate['name']}' performs the multi-step task inside one run."
    if path == "menu":
        return f"Native menu action '{candidate['name']}' reaches it in one call without screenshots."
    if path == "clarify":
        return "The request names neither an action nor an element: ask before touching the project."
    if candidate["score"] == 0.0:
        return "Only the UI can do this, and desktop control is off: enable it or do it by hand."
    return "The task needs the interface (dialog, palette, drag): computer vision is the only path."


def _why_not(candidate: dict, best: dict) -> str:
    if candidate["coverage"] < best["coverage"]:
        return "covers the task less completely"
    if COST[candidate["path"]]["tokens"] > COST[best["path"]]["tokens"]:
        return "costs more model calls/tokens for the same result"
    return "equal coverage, lower reliability"


# --------------------------------------------------------------------------- #
# Execution
# --------------------------------------------------------------------------- #
def execute_plan(steps: list[dict], run_tool=None, run_command=None, dry_run: bool = False) -> dict:
    """Run tool/command steps in order; stop at the first failure.

    ``run_tool(name, arguments)`` and ``run_command(name, params)`` are supplied by the server
    and apply the safety policy. Script, menu and desktop steps are returned as pending:
    they need their own tool (a script run, a menu id, or the model looking at screenshots).
    """
    results, pending = [], []
    for index, step in enumerate(steps):
        if "tool" in step and run_tool:
            result = run_tool(step["tool"], step.get("arguments") or {})
        elif "command" in step and run_command:
            result = run_command(step["command"], step.get("params") or {})
        else:
            pending.append(step)
            continue
        results.append({"step": step, "ok": result.get("ok", True), "result": result})
        if result.get("ok") is False:
            return {"ok": False, "results": results, "pending": pending + list(steps[index + 1:]),
                    "failed": step, "note": "Stopped at the first failed step."}
    return {"ok": True, "results": results, "pending": pending, "dryRun": dry_run,
            "note": "Pending steps need their own tool: script → archicad_script_run, menu → "
                    "archicad_run_menu_action, desktop → look at desktop_screenshot."}
