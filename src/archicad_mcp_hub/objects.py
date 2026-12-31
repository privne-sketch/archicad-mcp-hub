"""Objects for the project: a ready model, its .gsm, and a sane size.

«Поставь кресло» — это один запрос, и ответ на него один элемент в модели, а не разговор о том,
откуда взялся файл. Модуль проходит дорогу целиком:

1. ищет подходящий элемент в библиотеках самого проекта — встроенная библиотека Archicad
   идёт первой, и «кресло» из неё ставится без всякой загрузки (:func:`find_in_library`);
2. если в проекте ничего не подошло (или просят внешнюю модель), находит кандидатов по названию
   и категории (:func:`search`);
3. читает карточку модели и оставляет только те, где действительно есть библиотечный элемент
   Archicad (:func:`card`);
4. **до** загрузки архива заглядывает в его центральный каталог: запрос последних килобайтов
   показывает, есть ли внутри ``.gsm``, и архив в 30 МБ без нужного файла не качается
   (:func:`archive_has_gsm`);
5. скачивает архив и распаковывает **только** ``.gsm`` (:func:`download`);
6. кладёт файл во встроенную библиотеку, обновляет её, размещает экземпляр, измеряет его и
   приводит к разумному размеру (:func:`add_to_library`, :func:`place`, :func:`measure`,
   :func:`scale`);
7. запоминает скачанный архив в локальном индексе (:func:`remember`) — вместе с журналом сервера
   это и есть память о том, что уже взято.

В конце пользователь получает один вопрос: подходит эта модель или загрузить следующую.

Ничего проприетарного здесь нет: работа с каталогом — обычные HTTP-запросы к открытым страницам,
с архивом — стандартный :mod:`zipfile`, с моделью — публичные команды Tapir.
"""

from __future__ import annotations

import difflib
import json
import math
import os
import re
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

BASE_URL = "https://archibase.co"
USER_AGENT = "archicad-mcp-hub/1.0 (+https://github.com/privne-sketch/archicad-mcp-hub)"
CACHE_ENV = "ARCHICAD_MCP_OBJECTS_DIR"
PAGE_SIZE = 24

CATEGORIES = {
    0: "All",
    2: "Beds, Nightstands, Bedside Tables",
    3: "Chairs, Tables, Sofas",
    4: "Kitchen Furniture",
    5: "Bathtubs, Sinks, Sanitary Ware",
    6: "Home Decorations, Accessories",
    10: "Cabinets, Shelves, Racks",
    12: "Doors, Windows, Gates",
    16: "Geometry Forms",
    20: "Lamps, Chandeliers, Light Fixtures",
    22: "Gardening, Landscape Design",
    25: "Benches, Bins, Street Lighting",
    27: "People, Characters, Body Parts",
    28: "Cars, Trucks, Land Transport",
    31: "Sculptures, Bas-reliefs",
    222: "Home Appliances, Accessories",
    223: "Office Equipment, Stationery",
    427: "Curtains, Pillows, Carpets, Textile",
    441: "House Plants",
    553: "Mirrors, Mirror Frames",
    1055: "Buildings and Houses",
    2092: "Industrial and Construction Equipment",
}

# Слово запроса -> категория каталога. Русские основы вперёд: пользователь говорит по-русски.
CATEGORY_WORDS: dict[int, tuple[str, ...]] = {
    2: ("кровать", "кроват", "тахт", "bed", "nightstand"),
    3: ("кресл", "стул", "стол", "диван", "сиден", "табурет", "скамейк", "chair", "armchair",
        "table", "desk", "sofa", "couch", "stool", "bench", "сиденье"),
    4: ("кухн", "kitchen", "столешниц"),
    5: ("раковин", "умывал", "ванны", "ванн", "туалет", "унитаз", "смыв", "кран", "смесител",
        "душ", "sink", "faucet", "bath", "toilet", "shower", "биде"),
    6: ("декор", "ваз", "украшен", "картин", "decor", "vase", "свеч"),
    10: ("шкаф", "стеллаж", "полк", "cabinet", "shelf", "rack", "wardrobe", "тумб"),
    12: ("двер", "окн", "ворот", "door", "window", "gate", "портал"),
    16: ("геометр", "форма", "geometry", "примитив"),
    20: ("ламп", "светильник", "люстр", "бра", "торшер", "lamp", "chandelier", "light",
         "свет"),
    22: ("ландшафт", "сад", "garden", "landscape", "озеленен"),
    25: ("урн", "скаме", "фонар", "bench", "bin", "street", "мусор"),
    27: ("человек", "люд", "персонаж", "person", "people", "human", "фигур"),
    28: ("машин", "авто", "автомобил", "car", "truck", "vehicle", "транспорт"),
    31: ("скульпт", "барельеф", "sculpture", "стату"),
    222: ("холодильник", "плит", "стиральн", "телевизор", "телевиз", "appliance", "fridge",
          "tv", "печ", "микроволнов"),
    223: ("офис", "канцеляр", "office", "стул офисный"),
    427: ("штор", "подушк", "подуш", "ковёр", "ковер", "текстил", "curtain", "pillow", "carpet"),
    441: ("растен", "цвет", "дерев", "куст", "plant", "tree", "горш"),
    553: ("зеркал", "mirror"),
    1055: ("дом", "здани", "сооружен", "house", "building", "коттедж", "беседк"),
    2092: ("оборудован", "станк", "equipment", "machine", "механизм"),
}

# Как называются такие объекты в самом каталоге: каталог англоязычный.
NAME_WORDS: dict[int, tuple[str, ...]] = {
    2: ("bed", "nightstand"),
    3: ("chair", "armchair", "table", "desk", "sofa", "couch", "stool", "bench"),
    4: ("kitchen", "counter", "cabinet"),
    5: ("sink", "faucet", "bath", "toilet", "shower", "basin", "bidet"),
    6: ("vase", "decor", "candle", "picture", "frame"),
    10: ("cabinet", "shelf", "rack", "wardrobe", "bookcase"),
    12: ("door", "window", "gate"),
    16: ("geometry", "form", "shape"),
    20: ("lamp", "chandelier", "light", "sconce", "floor lamp"),
    22: ("garden", "landscape", "plant"),
    25: ("bench", "bin", "lamp", "street"),
    27: ("person", "people", "human", "man", "woman"),
    28: ("car", "truck", "vehicle"),
    31: ("sculpture", "statue", "relief"),
    222: ("fridge", "tv", "oven", "washer", "appliance"),
    223: ("office", "desk", "chair", "stationery"),
    427: ("curtain", "pillow", "carpet", "textile"),
    441: ("plant", "tree", "flower", "bush"),
    553: ("mirror",),
    1055: ("house", "building", "cottage"),
    2092: ("equipment", "machine", "tool"),
}

# Русское слово запроса -> как та же вещь называется в каталоге.
QUERY_SYNONYMS: dict[str, tuple[str, ...]] = {
    "кресл": ("armchair",), "стул": ("chair",), "табурет": ("stool",),
    "стол": ("table", "desk"), "диван": ("sofa", "couch"), "кроват": ("bed",),
    "ламп": ("lamp",), "светильник": ("lamp", "light"), "торшер": ("floor lamp",),
    "люстр": ("chandelier",), "бра": ("sconce",), "раковин": ("sink",),
    "ванн": ("bath",), "душ": ("shower",), "унитаз": ("toilet",), "биде": ("bidet",),
    "кран": ("faucet",), "смесител": ("faucet",), "шкаф": ("cabinet", "wardrobe"),
    "стеллаж": ("shelf", "rack"), "тумб": ("cabinet", "nightstand"),
    "зеркал": ("mirror",), "двер": ("door",), "окн": ("window",),
    "растен": ("plant",), "дерев": ("tree",), "цвет": ("flower",), "куст": ("bush",),
    "машин": ("car",), "авто": ("car",), "транспорт": ("vehicle",),
    "скульпт": ("sculpture",), "стату": ("statue",), "дом": ("house",),
    "здани": ("building",), "коттедж": ("cottage",), "ваз": ("vase",),
    "штор": ("curtain",), "подуш": ("pillow",), "ковер": ("carpet",), "ковёр": ("carpet"),
    "телевизор": ("tv",), "холодильник": ("fridge",), "беседк": ("gazebo",),
}

# Разумный размер наибольшей стороны объекта, метры. Модель, вышедшая за эти границы,
# масштабируется — так «кресло» не оказывается девятиметровым.
EXPECTED_SIZE: dict[int, tuple[float, float]] = {
    2: (0.5, 2.3),      # кровать — 2 м
    3: (0.4, 2.6),      # стул — 0.9, диван — 2.2
    4: (0.3, 3.0),
    5: (0.15, 2.0),     # смеситель — 0.2, ванна — 1.8
    6: (0.1, 2.0),
    10: (0.3, 2.5),
    12: (0.4, 3.0),     # дверь — 2.1
    16: (0.1, 5.0),
    20: (0.15, 3.0),    # люстра может быть ниже потолка
    22: (0.3, 10.0),
    25: (0.3, 5.0),
    27: (0.5, 2.2),     # человек — 1.8
    28: (2.0, 12.0),
    31: (0.3, 5.0),
    222: (0.2, 2.0),
    223: (0.1, 2.0),
    427: (0.1, 4.0),
    441: (0.2, 6.0),
    553: (0.3, 2.5),
    1055: (3.0, 60.0),
    2092: (0.3, 6.0),
}
DEFAULT_EXPECTED: tuple[float, float] = (0.2, 3.0)
LENGTH_TYPES = {"length"}
SIZE_NAMES = {"A", "B", "C"}  # параметры, в которых объекты часто хранят свой размер


class ObjectError(RuntimeError):
    """Модель не нашлась, не проверилась или не загрузилась."""


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
def _request(url: str, *, headers: dict[str, str] | None = None,
             timeout: float = 30.0) -> tuple[int, dict, bytes]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers or {}), exc.read()
    except OSError as exc:
        raise ObjectError(f"Каталог недоступен: {exc}") from exc


def _text(url: str) -> str:
    status, _, body = _request(url)
    if status != 200:
        raise ObjectError(f"Страница недоступна (HTTP {status}): {url}")
    return body.decode("utf-8", "replace")


def _plain(html: str) -> str:
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html or "", flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


# --------------------------------------------------------------------------- #
# Поиск
# --------------------------------------------------------------------------- #
_ITEM = re.compile(r'href="/download/([0-9a-f]{8})\.html"[^>]*'
                   r'title="Download Free 3D CAD model: ([^"]+)"')


def parse_listing(html: str) -> list[dict]:
    """Модели одной страницы каталога: ``[{id, name, pageUrl}]``."""
    items: list[dict] = []
    seen: set[str] = set()
    for match in _ITEM.finditer(html or ""):
        item_id, name = match.group(1), (match.group(2) or "").strip()
        if not name or item_id in seen:
            continue
        seen.add(item_id)
        items.append({"id": item_id, "name": name,
                      "pageUrl": f"{BASE_URL}/download/{item_id}.html"})
    return items


def categories_of(query: str) -> list[int]:
    """Категории каталога, в которых живут объекты из запроса.

    Слово запроса должно начинаться с основы категории: «настольная лампа» — это лампа, а не
    стол, хотя в слове «настольная» сидит «стол». Самая длинная подошедшая основа выигрывает.
    """
    words = re.findall(r"[a-zа-яё0-9]+", (query or "").casefold())
    matched: dict[int, int] = {}
    for category, stems in CATEGORY_WORDS.items():
        for stem in stems:
            if any(word.startswith(stem) for word in words):
                matched[category] = max(matched.get(category, 0), len(stem))
    if not matched:
        return []
    return sorted(matched, key=lambda category: (-matched[category], category))


def _has_stem(lowered: str, stem: str) -> bool:
    """Начинается ли слово названия с этой основы: «armchair» — не «chair»."""
    return bool(stem) and re.search(rf"(?<![a-z]){re.escape(stem)}", lowered) is not None


def _stems(query: str) -> tuple[str, ...]:
    """Английские основы, которыми каталог называет то, что названо в запросе."""
    words = re.findall(r"[a-zа-яё0-9]+", (query or "").casefold())
    stems = {word for word in words if word.isascii()}
    for stem, english in QUERY_SYNONYMS.items():
        if any(word.startswith(stem) for word in words):
            stems.update(english)
    return tuple(stems)


def _score(name: str, query: str, categories: list[int]) -> float:
    lowered = name.casefold()
    wanted = (query or "").casefold().strip()
    if wanted and wanted in lowered:
        return 1.0
    stems = _stems(query)
    if any(_has_stem(lowered, stem) for stem in stems):
        return 0.95
    for category in categories:
        if any(word in lowered for word in NAME_WORDS.get(category, ())):
            return 0.85
    return round(difflib.SequenceMatcher(None, lowered, wanted).ratio(), 3) if wanted else 0.0


def search(query: str, limit: int = 6, pages: int = 1,
           fetch=None) -> list[dict]:
    """Кандидаты по названию, лучший по имени первым.

    Серверного поиска у каталога нет, поэтому запрос превращается в категории (:func:`categories_of`)
    и обходится по страницам; имя каждого кандидата сравнивается с запросом. ``fetch`` подменяется
    в тестах, чтобы не ходить в сеть.
    """
    wanted = (query or "").casefold()
    categories = categories_of(wanted) or [0]
    getter = fetch or _text
    items: list[dict] = []
    for category in categories:
        for page in range(1, max(1, pages) + 1):
            html = getter(f"{BASE_URL}/gdl?category={category}&page={page}")
            for item in parse_listing(html):
                item["category"] = category
                item["categoryName"] = CATEGORIES.get(category, "")
                items.append(item)
            if len(items) >= max(PAGE_SIZE, limit * 4):
                break
    for item in items:
        item["score"] = _score(item["name"], wanted, categories)
    hits = [item for item in items if item["score"] > 0]
    hits.sort(key=lambda item: (-item["score"], len(item["name"]), item["name"]))
    return hits[:limit]


# --------------------------------------------------------------------------- #
# Карточка модели и проверка архива до загрузки
# --------------------------------------------------------------------------- #
_SIZE = re.compile(r"Size:\s*([0-9.]+)\s*([KMG])B", re.I)
_DOWNLOADS = re.compile(r"Downloads:\s*([0-9]+)")
_AUTHOR = re.compile(r"Added by:\s*(.{1,60}?)\s*(?:Resource|$)")
_TITLE = re.compile(r"<title>\s*3D Model\s+(.*?)\s*\|", re.S)
# The model's own picture, not the site's logo: the previews live under /storage/ or /resized/.
_PREVIEW = re.compile(r'<img[^>]+src="(https://[^"]*(?:storage|resized)[^"]*\.(?:jpg|png))"', re.I)


def card(item_id: str, fetch=None) -> dict:
    """Карточка модели: название, размер, число скачиваний, кто добавил, есть ли ``.gsm``."""
    url = f"{BASE_URL}/download/{item_id}.html"
    html = (fetch or _text)(url)
    text = _plain(html)
    size = _SIZE.search(text)
    downloads = _DOWNLOADS.search(text)
    author = _AUTHOR.search(text)
    title = _TITLE.search(html)
    preview = _PREVIEW.search(html)
    formats = sorted({match.casefold() for match in re.findall(r"\*\.(gsm|obj|3ds|max|fbx|dxf)",
                                                              text, re.I)})
    return {
        "id": item_id,
        "name": (title.group(1).strip() if title else f"model {item_id}"),
        "sizeMB": (float(size.group(1)) / (1024 if size.group(2).upper() == "K" else 1)
                   if size else None),
        "downloads": int(downloads.group(1)) if downloads else None,
        "author": author.group(1).strip() if author else None,
        "formats": formats,
        "hasGsm": "gsm" in formats,
        "downloadUrl": f"{BASE_URL}/download/count/{item_id}.html",
        "pageUrl": url,
        "previewUrl": preview.group(1) if preview else None,
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Остановиться на первом ответе: нужна только ссылка на архив, а не сам архив."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, D102
        return None


def download_target(count_url: str) -> str:
    """Адрес архива за счётчиком скачиваний — без загрузки самого архива."""
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(count_url, headers={"User-Agent": USER_AGENT})
    try:
        with opener.open(request, timeout=30) as response:
            body = response.read(4096).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        location = (exc.headers or {}).get("Location")
        if exc.code in (301, 302, 303, 307, 308) and location:
            return urllib.parse.urljoin(count_url, location)
        raise ObjectError(f"Архив недоступен (HTTP {exc.code}).") from exc
    except OSError as exc:
        raise ObjectError(f"Архив недоступен: {exc}") from exc
    match = re.search(r"https?://[^\"'\s<>]+\.zip", body, re.I)
    if match:
        return match.group(0)
    raise ObjectError("Ссылка на архив не найдена.")


def zip_entries(zip_url: str, tail: int = 262144) -> list[tuple[str, int]]:
    """Содержимое архива без его загрузки: центральный каталог лежит в конце файла."""
    status, _, body = _request(zip_url, headers={"Range": f"bytes=-{tail}"})
    if status not in (200, 206):
        raise ObjectError(f"Архив недоступен (HTTP {status}).")
    entries: list[tuple[str, int]] = []
    position = 0
    while True:
        position = body.find(b"PK\x01\x02", position)
        if position < 0 or position + 46 > len(body):
            break
        try:
            size, name_length, extra_length, comment_length = struct.unpack(
                "<IHHH", body[position + 24:position + 34])
            name = body[position + 46:position + 46 + name_length].decode("utf-8", "replace")
        except struct.error:
            break
        entries.append((name, size))
        position += 46 + name_length + extra_length + comment_length
    return entries


def archive_has_gsm(zip_url: str) -> bool | None:
    """Есть ли в архиве ``.gsm``; ``None``, когда каталог не прочитался и архив придётся качать."""
    try:
        entries = zip_entries(zip_url)
    except ObjectError:
        return None
    if not entries:
        return None
    return any(name.casefold().endswith(".gsm") for name, _ in entries)


# --------------------------------------------------------------------------- #
# Загрузка: из архива остаётся только .gsm
# --------------------------------------------------------------------------- #
def cache_dir() -> Path:
    """Папка, где лежат скачанные модели и индекс."""
    return Path(os.environ.get(CACHE_ENV) or Path.home() / ".archicad-mcp-hub" / "objects")


def index_path() -> Path:
    return cache_dir() / "index.json"


def load_index() -> list[dict]:
    """Скачанные архивы: что взято, где лежит .gsm и каким элементом он стал."""
    path = index_path()
    if not path.exists():
        return []
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def remember(record: dict) -> dict:
    """Запомнить скачанный архив: модель, её .gsm и элемент, в который она превратилась."""
    rows = [row for row in load_index() if row.get("id") != record.get("id")]
    rows.append({**record, "addedAt": record.get("addedAt") or time.strftime("%Y-%m-%dT%H:%M:%S")})
    path = index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return record


def find_downloaded(item_id: str = "", name: str = "") -> dict | None:
    """Уже скачанная модель по идентификатору или по имени, если она есть."""
    wanted = (name or "").casefold()
    for row in load_index():
        if item_id and row.get("id") == item_id:
            return row
        if wanted and str(row.get("name", "")).casefold() == wanted:
            return row
    return None


def download(item_id: str, name: str = "", zip_url: str = "",
             destination: str | Path | None = None) -> dict:
    """Скачать архив и оставить от него только ``.gsm``.

    Архив после распаковки удаляется: в проекте нужен библиотечный элемент, а не 30 МБ рендерных
    форматов. Скачанное запоминается в индексе (:func:`remember`).
    """
    folder = Path(destination) if destination else cache_dir() / item_id
    folder.mkdir(parents=True, exist_ok=True)
    url = zip_url or download_target(f"{BASE_URL}/download/count/{item_id}.html")
    status, _, body = _request(url, timeout=300)
    if status != 200:
        raise ObjectError(f"Архив не скачался (HTTP {status}).")
    archive_path = folder / "archive.zip"
    archive_path.write_bytes(body)
    try:
        with zipfile.ZipFile(archive_path) as archive:
            gsm = [info for info in archive.infolist() if info.filename.casefold().endswith(".gsm")]
            if not gsm:
                raise ObjectError("В архиве нет .gsm: модели для Archicad здесь нет.")
            entries = [(info.filename, info.file_size) for info in archive.infolist()]
            data = archive.read(gsm[0])
    except zipfile.BadZipFile as exc:
        raise ObjectError(f"Архив повреждён: {exc}") from exc
    finally:
        archive_path.unlink(missing_ok=True)
    stem = Path(gsm[0].filename).stem
    gsm_path = folder / f"{stem}.gsm"
    gsm_path.write_bytes(data)
    record = {"id": item_id, "name": name or stem, "gsm": str(gsm_path),
              "sizeMB": round(len(data) / 1_048_576, 3), "entries": entries,
              "elementGuid": None, "query": None}
    remember(record)
    return record


def gsm_is_valid(path: str | Path) -> bool:
    """Настоящий ли это библиотечный элемент GDL: в заголовке должны быть его сигнатуры."""
    try:
        head = Path(path).read_bytes()[:128]
    except OSError:
        return False
    return any(signature in head for signature in (b"MYSG", b"GSYM", b"DAEH", b"HEAD"))


# --------------------------------------------------------------------------- #
# Размер
# --------------------------------------------------------------------------- #
def expected_size(query: str) -> tuple[float, float]:
    """Разумные границы наибольшей стороны объекта, метры."""
    for category in categories_of((query or "").casefold()):
        if category in EXPECTED_SIZE:
            return EXPECTED_SIZE[category]
    return DEFAULT_EXPECTED


def scale_factor(dims: dict, expected: tuple[float, float]) -> float:
    """1.0, если размер уже разумный, иначе множитель, который его делает разумным."""
    values = [float(value) for value in (dims or {}).values()
              if isinstance(value, (int, float)) and value > 0]
    if not values:
        return 1.0
    longest = max(values)
    low, high = expected
    if low * 0.5 <= longest <= high * 1.5:
        return 1.0
    middle = math.sqrt(low * high)
    return _nice(middle / longest)


def _nice(factor: float) -> float:
    """Округлить множитель до понятного: 0.001 вместо 0.00113, 0.01 вместо 0.0097."""
    if factor <= 0:
        return 1.0
    base = 10 ** math.floor(math.log10(factor))
    for multiple in (1.0, 2.0, 2.5, 5.0, 10.0):
        candidate = base * multiple
        if 0.75 <= factor / candidate <= 1.5:
            return round(candidate, 6)
    return round(factor, 4)


def scale_parameters(parameters: list[dict], factor: float) -> list[dict]:
    """Параметры, которые надо записать обратно: все длины, умноженные на множитель.

    У большинства библиотечных элементов размер лежит в параметрах типа ``Length``. Если их нет,
    берутся параметры ``A``, ``B``, ``C`` — в них объекты часто хранят габариты.
    """
    changed: list[dict] = []
    for parameter in parameters or []:
        value = parameter.get("value")
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            continue
        if str(parameter.get("type", "")).casefold() in LENGTH_TYPES:
            changed.append({"name": parameter.get("name"), "value": round(value * factor, 6)})
    if changed:
        return changed
    for parameter in parameters or []:
        if str(parameter.get("name", "")).upper() not in SIZE_NAMES:
            continue
        value = parameter.get("value")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            changed.append({"name": parameter.get("name"), "value": round(value * factor, 6)})
    return changed


# --------------------------------------------------------------------------- #
# Archicad: библиотека, экземпляр, измерение, масштаб
# --------------------------------------------------------------------------- #
def _runner(client, run=None):
    """``run(command, params)``: обёртка сервера с политикой или прямой вызов клиента."""
    return run or (lambda command, params: client.run(command, params, tapir=True))


# Типы элементов, которые можно поставить как объект: макросы, картинки и схемы пропускаются.
PLACEABLE_TYPES = ("Object", "Lamp", "Window", "Door", "Skylight", "OpeningSymbol", "Room", "Label")


def library_parts(client, run=None) -> list[dict]:
    """Все библиотечные элементы, доступные проекту: встроенная библиотека, проектные, BIMcloud."""
    result = _runner(client, run)("GetAvailableLibraryParts", {}) or {}
    return [item for item in result.get("libraryParts") or [] if isinstance(item, dict)]


def find_in_library(client, query: str, run=None, limit: int = 5) -> list[dict]:
    """Готовые элементы проекта, подходящие по названию: лучшие первыми.

    Встроенная библиотека Archicad отвечает на «кресло» своим ``Armchair 01`` — и тогда внешняя
    модель вообще не нужна. Название сравнивается с теми же основами, что и каталог (:func:`_stems`).
    """
    wanted = (query or "").casefold().strip()
    stems = _stems(query)
    scored: list[dict] = []
    for part in library_parts(client, run=run):
        if part.get("typeId") not in PLACEABLE_TYPES:
            continue
        file_name = str(part.get("fileName") or "")
        name = str(part.get("documentName") or file_name[:-4] or "")
        if not name:
            continue
        lowered = name.casefold()
        if wanted and wanted in lowered:
            score = 1.0
        elif any(_has_stem(lowered, stem) for stem in stems):
            score = 0.95
        else:
            continue
        scored.append({"score": score, "name": name, "fileName": file_name,
                       "typeId": part.get("typeId"), "guid": part.get("guid")})
    scored.sort(key=lambda row: (-row["score"], len(row["name"]), row["name"]))
    return scored[:limit]


def place_from_library(client, match: dict, x: float = 0.0, y: float = 0.0, z: float = 0.0,
                       run=None) -> dict:
    """Разместить готовый элемент проекта: сначала под его именем, затем под именем файла."""
    last: Exception | None = None
    for name in (match.get("name"), str(match.get("fileName") or "")[:-4]):
        if not name:
            continue
        try:
            return place(client, name, x, y, z, run=run)
        except ObjectError as exc:
            last = exc
    raise ObjectError(f"Элемент «{match.get('name')}» не размещён: {last}")


def add_to_library(client, gsm_path: str | Path, run=None) -> dict:
    """Положить ``.gsm`` во встроенную библиотеку проекта и обновить её."""
    execute = _runner(client, run)
    path = Path(gsm_path)
    output = f"{path.stem}.gsm"
    execute("AddFilesToEmbeddedLibrary", {
        "files": [{"inputPath": str(path), "outputPath": output, "type": "Object"}],
        "overwriteExisting": True,
    })
    execute("ReloadLibraries", {})
    return {"outputPath": output, "name": available_name(client, path.stem, run=execute)}


def available_name(client, stem: str, run=None) -> str:
    """Имя, под которым загруженный элемент отвечает в проекте."""
    execute = _runner(client, run)
    result = execute("GetAvailableLibraryParts", {"filterByTypeId": "Object"}) or {}
    names = [str(item.get("fileName") or item.get("documentName") or "")
             for item in result.get("libraryParts") or [] if isinstance(item, dict)]
    names = [name for name in names if name]
    wanted = stem.casefold()
    for name in names:
        if name.casefold() in {wanted, f"{wanted}.gsm"}:
            return name[:-4] if name.casefold().endswith(".gsm") else name
    close = difflib.get_close_matches(f"{stem}.gsm", names, n=1, cutoff=0.6)
    if close:
        return close[0][:-4] if close[0].casefold().endswith(".gsm") else close[0]
    return stem


def place(client, name: str, x: float = 0.0, y: float = 0.0, z: float = 0.0,
          run=None) -> dict:
    """Разместить экземпляр загруженного элемента в проекте."""
    execute = _runner(client, run)
    result = execute("CreateObjects", {"objectsData": [{
        "libraryPartName": name,
        "coordinates": {"x": float(x), "y": float(y), "z": float(z)}}]}) or {}
    rows = result.get("elements") or []
    if not rows:
        raise ObjectError(f"Объект «{name}» не размещён: Archicad не вернул элемент.")
    if rows[0].get("error"):
        raise ObjectError("Объект «{}» не размещён: {}".format(
            name, (rows[0].get("error") or {}).get("message", "неизвестная ошибка")))
    guid = ((rows[0].get("elementId") or {}).get("guid")) or ""
    if not guid:
        raise ObjectError(f"Объект «{name}» размещён без идентификатора.")
    return {"guid": guid, "name": name, "x": float(x), "y": float(y), "z": float(z)}


def measure(client, guid: str, run=None) -> dict:
    """Габариты размещённого объекта по его 3D-ограничивающей коробке, метры."""
    result = _runner(client, run)("Get3DBoundingBoxes",
                                  {"elements": [{"elementId": {"guid": guid}}]}) or {}
    boxes = result.get("boundingBoxes3D") or []
    if not boxes or boxes[0].get("error"):
        return {}
    box = boxes[0]
    dims = {}
    for axis in ("x", "y", "z"):
        low, high = box.get(f"{axis}Min"), box.get(f"{axis}Max")
        if isinstance(low, (int, float)) and isinstance(high, (int, float)):
            dims[axis] = round(abs(high - low), 4)
    return dims


def scale(client, guid: str, factor: float, run=None) -> dict:
    """Масштабировать размещённый объект через его параметры длины."""
    if not factor or factor == 1.0:
        return {"applied": False, "factor": 1.0, "parameters": [],
                "note": "Размер уже разумный: масштаб не менялся."}
    execute = _runner(client, run)
    result = execute("GetGDLParametersOfElements",
                     {"elements": [{"elementId": {"guid": guid}}]}) or {}
    rows = result.get("gdlParametersOfElements") or []
    parameters = (rows[0].get("parameters") if rows else None) or []
    changed = scale_parameters(parameters, float(factor))
    if not changed:
        return {"applied": False, "factor": float(factor), "parameters": [],
                "note": "У элемента нет параметров длины: масштаб не изменён."}
    execute("SetGDLParametersOfElements", {"elementsWithGDLParameters": [
        {"elementId": {"guid": guid}, "gdlParameters": changed}]})
    return {"applied": True, "factor": float(factor),
            "parameters": [row["name"] for row in changed],
            "note": f"Параметры длины умножены на {factor}."}


def delete(client, guid: str, run=None) -> bool:
    """Убрать неподошедший экземпляр, чтобы следующая модель не легла рядом."""
    if not guid:
        return False
    try:
        _runner(client, run)("DeleteElements", {"elements": [{"elementId": {"guid": guid}}]})
    except Exception:  # noqa: BLE001 - the model may already be gone
        return False
    return True


__all__ = [
    "BASE_URL",
    "CATEGORIES",
    "CATEGORY_WORDS",
    "DEFAULT_EXPECTED",
    "EXPECTED_SIZE",
    "ObjectError",
    "add_to_library",
    "archive_has_gsm",
    "available_name",
    "cache_dir",
    "card",
    "categories_of",
    "delete",
    "download",
    "download_target",
    "expected_size",
    "find_downloaded",
    "find_in_library",
    "gsm_is_valid",
    "index_path",
    "library_parts",
    "load_index",
    "measure",
    "parse_listing",
    "place",
    "place_from_library",
    "remember",
    "scale",
    "scale_factor",
    "scale_parameters",
    "search",
    "zip_entries",
]
