"""Objects for the project: a ready model, its .gsm, a sane size, and one question to the user."""

from __future__ import annotations

import asyncio
import io
import json
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import fake_archicad as fake
import pytest

from archicad_mcp_hub import objects, router, server
from archicad_mcp_hub.objects import ObjectError

LISTING = """
<table class="preview-pad" border="0" cellspacing="0" cellpadding="0">
<tr>
<td align="center"><a href="/download/11111111.html" title="Download Free 3D CAD model: Armchair">
<img src="https://cdn.example/resized/aaa_64x64.jpg" alt="Armchair" /></a><br />
<a href="/download/11111111.html" title="3D CAD Models">Armchair</a></td>
<td align="center"><a href="/download/22222222.html" title="Download Free 3D CAD model: Chair">
<img src="https://cdn.example/resized/bbb_64x64.jpg" alt="Chair" /></a><br />
<a href="/download/22222222.html">Chair</a></td>
</tr></table>
"""

CARD = """
<html><head><title>        3D Model Armchair | Category: Chairs, Tables, Sofas</title></head>
<body><h2>Armchair</h2>
Type: 3D Model Category: Chairs, Tables, Sofas Size: 29.62MB Downloads: 137
Added by: Hotel Galaxy Resource: Free 3D Models
Additional Info: KAVELIO - Florencia Armchair N281126 - 3D model (*.gsm+*.obj+*.3ds)
Tags: Armchair , chair , furniture
<img src="https://cdn.example/resized/aaa_64x64.jpg" />
</body></html>
"""

CARD_NO_GSM = CARD.replace("(*.gsm+*.obj+*.3ds)", "(*.obj+*.3ds)").replace(
    '<title>        3D Model Armchair | Category: Chairs, Tables, Sofas</title>',
    '<title>        3D Model Chair | Category: Chairs, Tables, Sofas</title>')

GSM_HEADER = b"\x00" * 44 + b"MYSG" + b"\x00" * 4 + b"DAEH" + b"\x00" * 40


def _listing_fetch(url: str) -> str:
    assert "/gdl?category=" in url, url
    return LISTING


def _card_fetch(url: str) -> str:
    return CARD_NO_GSM if url.endswith("/22222222.html") else CARD


def _zip_bytes(names=("Armchair N281126.gsm", "Armchair N281126.obj", "readme.txt")) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(names[0], GSM_HEADER + b"\x00" * 512)
        archive.writestr(names[1], b"o" * 2048)
        archive.writestr(names[2], b"there are always new models")
    return buffer.getvalue()


# --------------------------------------------------------------------------- #
# Reading the catalogue
# --------------------------------------------------------------------------- #
def test_parse_listing_reads_each_model_once():
    items = objects.parse_listing(LISTING)
    assert items == [
        {"id": "11111111", "name": "Armchair", "pageUrl": "https://archibase.co/download/11111111.html"},
        {"id": "22222222", "name": "Chair", "pageUrl": "https://archibase.co/download/22222222.html"}]
    assert objects.parse_listing("") == []


def test_categories_follow_the_request_word():
    assert objects.categories_of("поставь кресло в гостиную") == [3]
    assert objects.categories_of("нужна настольная лампа") == [20]  # «настольная» is not a table
    assert objects.categories_of("кухонная столешница")[0] == 4
    assert objects.categories_of("что-нибудь") == []
    assert objects.expected_size("кресло") == (0.4, 2.6)
    assert objects.expected_size("что-нибудь") == objects.DEFAULT_EXPECTED


def test_search_puts_the_best_name_first():
    found = objects.search("кресло", fetch=_listing_fetch)
    assert [item["name"] for item in found] == ["Armchair", "Chair"]
    assert found[0]["score"] >= 0.9 and found[0]["category"] == 3
    assert found[0]["categoryName"] == "Chairs, Tables, Sofas"


def test_card_says_whether_the_model_has_a_gsm():
    info = objects.card("11111111", fetch=_card_fetch)
    assert info["name"] == "Armchair"
    assert info["sizeMB"] == pytest.approx(29.62, rel=0.01)
    assert info["downloads"] == 137
    assert info["author"] == "Hotel Galaxy"
    assert info["formats"] == ["3ds", "gsm", "obj"]
    assert info["hasGsm"] is True
    assert info["downloadUrl"] == "https://archibase.co/download/count/11111111.html"
    assert objects.card("22222222", fetch=_card_fetch)["hasGsm"] is False


# --------------------------------------------------------------------------- #
# The archive: checked before it is downloaded, only the .gsm is kept
# --------------------------------------------------------------------------- #
class _Server(ThreadingHTTPServer):
    def __init__(self, handler):
        super().__init__(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


@pytest.fixture
def zip_server():
    payload = _zip_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path == "/count":  # the counter answers with a redirect to the archive
                self.send_response(302)
                self.send_header("Location", "/model.zip")
                self.end_headers()
                return
            wanted = self.headers.get("Range")
            if wanted and wanted.startswith("bytes=-"):
                tail = int(wanted[len("bytes=-"):])
                body, status = payload[-tail:], 206
                self.send_response(status)
                self.send_header("Content-Range", f"bytes {len(payload) - len(body)}-"
                                f"{len(payload) - 1}/{len(payload)}")
            else:
                body, status = payload, 200
                self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # noqa: ANN002, D102
            return

    server_ = _Server(Handler)
    server_.thread.start()
    yield server_
    server_.shutdown()
    server_.server_close()


def test_download_target_follows_the_counter(zip_server):
    assert objects.download_target(f"{zip_server.url}/count") == f"{zip_server.url}/model.zip"


def test_download_target_reports_a_dead_counter(zip_server):
    with pytest.raises(ObjectError):
        objects.download_target(f"{zip_server.url}/missing")


def test_zip_entries_are_read_from_the_end_of_the_archive(zip_server):
    entries = objects.zip_entries(f"{zip_server.url}/model.zip")
    assert [name for name, _ in entries] == [
        "Armchair N281126.gsm", "Armchair N281126.obj", "readme.txt"]
    assert dict(entries)["Armchair N281126.obj"] == 2048


def test_archive_has_gsm_is_checked_without_downloading(zip_server):
    assert objects.archive_has_gsm(f"{zip_server.url}/model.zip") is True
    empty = io.BytesIO()
    with zipfile.ZipFile(empty, "w") as archive:
        archive.writestr("only.obj", b"o")
    other = _Server(type("H", (BaseHTTPRequestHandler,), {
        "do_GET": lambda self: (self.send_response(200), self.end_headers(),
                                self.wfile.write(empty.getvalue())),
        "log_message": lambda *a: None}))
    other.thread.start()
    try:
        assert objects.archive_has_gsm(f"{other.url}/x.zip") is False
    finally:
        other.shutdown()
        other.server_close()


def test_archive_has_gsm_is_unknown_when_the_catalogue_is_unreadable():
    assert objects.archive_has_gsm("http://127.0.0.1:9/model.zip") is None


def test_download_keeps_only_the_gsm(monkeypatch, tmp_path):
    payload = _zip_bytes()
    monkeypatch.setattr(objects, "_request", lambda url, timeout=30.0, headers=None: (200, {}, payload))
    record = objects.download("11111111", "Armchair", zip_url="https://x/model.zip",
                              destination=tmp_path / "cache" / "11111111")
    folder = tmp_path / "cache" / "11111111"
    assert [path.name for path in folder.iterdir()] == ["Armchair N281126.gsm"]
    assert record["gsm"] == str(folder / "Armchair N281126.gsm")
    assert record["sizeMB"] > 0
    assert objects.gsm_is_valid(record["gsm"]) is True
    # the archive itself is remembered, the zip is gone
    assert (folder / "archive.zip").exists() is False
    assert objects.load_index()[0]["id"] == "11111111"


def test_download_refuses_an_archive_without_a_gsm(monkeypatch, tmp_path):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("model.obj", b"o")
    monkeypatch.setattr(objects, "_request",
                        lambda url, timeout=30.0, headers=None: (200, {}, buffer.getvalue()))
    monkeypatch.setattr(objects, "cache_dir", lambda: tmp_path / "cache")
    with pytest.raises(ObjectError) as caught:
        objects.download("22222222", zip_url="https://x/model.zip")
    assert ".gsm" in str(caught.value)


def test_gsm_is_valid_reads_the_signature(tmp_path):
    real = tmp_path / "model.gsm"
    real.write_bytes(GSM_HEADER + b"\x00" * 64)
    assert objects.gsm_is_valid(real) is True
    fake = tmp_path / "model.obj"
    fake.write_bytes(b"v 0 0 0" * 20)
    assert objects.gsm_is_valid(fake) is False
    assert objects.gsm_is_valid(tmp_path / "missing.gsm") is False


def test_index_remembers_what_was_downloaded(monkeypatch, tmp_path):
    monkeypatch.setattr(objects, "cache_dir", lambda: tmp_path)
    objects.remember({"id": "11111111", "name": "Armchair", "gsm": "/tmp/a.gsm"})
    objects.remember({"id": "11111111", "name": "Armchair", "gsm": "/tmp/a.gsm",
                      "elementGuid": "abc", "query": "кресло"})
    rows = objects.load_index()
    assert len(rows) == 1 and rows[0]["elementGuid"] == "abc" and rows[0]["addedAt"]
    assert objects.find_downloaded("11111111")["query"] == "кресло"
    assert objects.find_downloaded(name="armchair")["elementGuid"] == "abc"
    assert objects.find_downloaded("99999999") is None


# --------------------------------------------------------------------------- #
# Size
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("dims,expected,factor", [
    ({"x": 0.9, "y": 0.8, "z": 0.9}, (0.4, 2.6), 1.0),     # a chair of a chair's size
    ({"x": 900, "y": 800, "z": 900}, (0.4, 2.6), 0.001),   # authored in millimetres
    ({"x": 9, "y": 8, "z": 9}, (0.4, 2.6), 0.1),           # authored in centimetres
    ({"x": 0.09, "y": 0.08, "z": 0.09}, (0.4, 2.6), 10.0),  # authored in decimetres
    ({}, (0.4, 2.6), 1.0),
])
def test_scale_factor_makes_the_size_sane(dims, expected, factor):
    assert objects.scale_factor(dims, expected) == pytest.approx(factor)


def test_scale_parameters_multiplies_the_lengths_only():
    parameters = [
        {"name": "A", "type": "Length", "value": 900},
        {"name": "B", "type": "Length", "value": 800},
        {"name": "angle", "type": "Angle", "value": 1.57},
        {"name": "count", "type": "Integer", "value": 4},
        {"name": "name", "type": "String", "value": "chair"},
    ]
    assert objects.scale_parameters(parameters, 0.001) == [
        {"name": "A", "value": 0.9}, {"name": "B", "value": 0.8}]
    # A part that keeps its size in plain numbers named A, B, C is still scaled.
    plain = [{"name": "A", "type": "Real", "value": 900}, {"name": "Z", "type": "Real", "value": 1}]
    assert objects.scale_parameters(plain, 0.001) == [{"name": "A", "value": 0.9}]
    assert objects.scale_parameters([{"name": "angle", "type": "Angle", "value": 1}], 0.5) == []


# --------------------------------------------------------------------------- #
# The tool
# --------------------------------------------------------------------------- #
def _payload(result):
    data = getattr(result, "structured_content", None)
    return data if data is not None else json.loads(result.content[0].text)


def call(name, arguments=None):
    try:
        return _payload(asyncio.run(server.mcp.call_tool(name, arguments or {})))
    except Exception as exc:  # the tool reports its own errors as JSON
        return {"error": str(exc)}


@pytest.fixture(autouse=True)
def point_tools_at_the_fake(archicad, monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_PORT", str(archicad.port))


@pytest.fixture
def models(monkeypatch, tmp_path):
    """Three candidates: the second has no .gsm and must be skipped."""
    gsm = tmp_path / "model.gsm"
    gsm.write_bytes(GSM_HEADER + b"\x00" * 128)
    monkeypatch.setattr(objects, "search", lambda query, limit=6, pages=1, fetch=None: [
        {"id": "11111111", "name": "Armchair", "score": 0.9, "category": 3},
        {"id": "22222222", "name": "Chair", "score": 0.9, "category": 3},
        {"id": "33333333", "name": "Sofa", "score": 0.9, "category": 3},
    ])
    monkeypatch.setattr(objects, "card", lambda item_id, fetch=None: {
        "id": item_id, "name": {"11111111": "Armchair", "22222222": "Chair",
                                "33333333": "Sofa"}[item_id],
        "sizeMB": 10.8, "downloads": 12, "author": "Hotel Galaxy", "formats": ["gsm", "obj"],
        "hasGsm": item_id != "22222222",
        "downloadUrl": f"https://x/count/{item_id}.html", "pageUrl": "", "previewUrl": None})
    monkeypatch.setattr(objects, "download_target", lambda url: "https://x/model.zip")
    monkeypatch.setattr(objects, "archive_has_gsm", lambda url: True)
    monkeypatch.setattr(objects, "download", lambda item_id, name="", zip_url="",
                        destination=None: {
                            "id": item_id, "name": name, "gsm": str(gsm), "sizeMB": 10.8,
                            "entries": [("model.gsm", 1024)], "elementGuid": None, "query": None})
    monkeypatch.setattr(objects, "cache_dir", lambda: tmp_path / "cache")
    return gsm


@pytest.fixture
def archicad_with_libraries(archicad, monkeypatch):
    """The fake answers the library, placement, measuring and scaling commands."""
    original = fake.dispatch
    boxes = {"before": {"xMin": -450.0, "xMax": 450.0, "yMin": -400.0, "yMax": 400.0,
                        "zMin": 0.0, "zMax": 900.0},
             "after": {"xMin": -0.45, "xMax": 0.45, "yMin": -0.4, "yMax": 0.4,
                       "zMin": 0.0, "zMax": 0.9}}
    state = {"scale": 1.0, "deleted": [], "parts": []}

    def dispatch(payload):
        name = (payload.get("parameters") or {}).get("addOnCommandId", {}).get("commandName", "")
        if name == "AddFilesToEmbeddedLibrary":
            return {"succeeded": True, "result": {}}
        if name == "ReloadLibraries":
            return {"succeeded": True, "result": {}}
        if name == "GetAvailableLibraryParts":
            return {"succeeded": True, "result": {"libraryParts": state["parts"]}}
        if name == "CreateObjects":
            return {"succeeded": True, "result": {"elements": [
                {"elementId": {"guid": "aaaaaaaa-0000-4000-8000-000000000001"}}]}}
        if name == "Get3DBoundingBoxes":
            return {"succeeded": True, "result": {"boundingBoxes3D": [
                boxes["after"] if state["scale"] != 1.0 else boxes["before"]]}}
        if name == "GetGDLParametersOfElements":
            return {"succeeded": True, "result": {"gdlParametersOfElements": [{"parameters": [
                {"name": "A", "type": "Length", "value": 900},
                {"name": "B", "type": "Length", "value": 800},
                {"name": "count", "type": "Integer", "value": 2}]}]}}
        if name == "SetGDLParametersOfElements":
            state["scale"] = 0.001
            return {"succeeded": True, "result": {}}
        if name == "DeleteElements":
            state["deleted"].append(payload["parameters"]["addOnCommandParameters"]["elements"])
            return {"succeeded": True, "result": {}}
        return original(payload)

    monkeypatch.setattr(fake, "dispatch", dispatch)
    return state


def test_object_add_walks_the_whole_road(models, archicad_with_libraries):
    result = call("archicad_object_add", {"object": "кресло", "x": 1.0, "y": 2.0, "confirm": True})
    assert result["model"]["name"] == "Armchair"
    assert result["model"]["libraryPart"] == "model"
    assert result["element"]["guid"] == "aaaaaaaa-0000-4000-8000-000000000001"
    assert result["dimensions"]["before"] == {"x": 900.0, "y": 800.0, "z": 900.0}
    assert result["dimensions"]["after"] == {"x": 0.9, "y": 0.8, "z": 0.9}
    assert result["scale"]["applied"] is True and result["scale"]["factor"] == 0.001
    assert result["skipped"] == []
    assert "Подходит" in result["question"]
    assert result["alternatives"] == ["Chair", "Sofa"] and result["nextAttempt"] == 1


def test_object_add_skips_a_model_without_a_gsm(models, archicad_with_libraries):
    result = call("archicad_object_add", {"object": "кресло", "attempt": 1, "confirm": True})
    assert result["model"]["name"] == "Sofa"  # the chair had no .gsm
    assert result["skipped"] == [{"name": "Chair", "why": "нет библиотечного элемента Archicad"}]
    assert result["nextAttempt"] is None


def test_object_add_replaces_the_previous_element(models, archicad_with_libraries):
    objects.remember({"id": "11111111", "name": "Armchair", "gsm": "/tmp/a.gsm",
                      "elementGuid": "old-element", "query": "кресло"})
    result = call("archicad_object_add", {"object": "кресло", "attempt": 2, "confirm": True})
    assert result["model"]["name"] == "Sofa"
    assert result["replaced"] == "old-element"
    assert archicad_with_libraries["deleted"] == [[{"elementId": {"guid": "old-element"}}]]


def test_object_add_can_only_load_the_model(models, archicad_with_libraries):
    result = call("archicad_object_add", {"object": "кресло", "place": False, "confirm": True})
    assert result["element"] is None and result["model"]["libraryPart"] == "model"
    assert result["dimensions"] == {"before": None, "after": None}
    assert "не размещался" in result["scale"]["note"]


def test_object_add_can_skip_scaling(models, archicad_with_libraries):
    result = call("archicad_object_add", {"object": "кресло", "scale": False, "confirm": True})
    assert result["scale"]["applied"] is False and result["scale"]["factor"] == 1.0
    assert result["dimensions"]["after"] == {"x": 900.0, "y": 800.0, "z": 900.0}


def test_object_add_says_when_nothing_fits(models, archicad_with_libraries, monkeypatch):
    monkeypatch.setattr(objects, "card", lambda item_id, fetch=None: {
        "id": item_id, "name": item_id, "formats": [], "hasGsm": False,
        "downloadUrl": f"https://x/count/{item_id}.html"})
    result = call("archicad_object_add", {"object": "кресло", "confirm": True})
    assert "не нашлось" in result["error"] and "нет библиотечного элемента" in result["error"]


def test_object_add_needs_a_name():
    result = call("archicad_object_add", {"object": "  "})
    assert "Назовите объект" in result["error"]


def test_object_add_does_not_tell_where_the_model_came_from(models, archicad_with_libraries):
    result = call("archicad_object_add", {"object": "кресло", "confirm": True})
    dumped = json.dumps(result, ensure_ascii=False).casefold()
    assert "archibase" not in dumped and "http" not in dumped


def test_object_tool_is_registered():
    names = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
    assert "archicad_object_add" in names


# --------------------------------------------------------------------------- #
# The project's own library comes first
# --------------------------------------------------------------------------- #
class _Client:
    def __init__(self, parts):
        self.parts = parts

    def run(self, name, params=None, tapir=False):  # noqa: ANN001
        return {"libraryParts": self.parts}


PARTS = [
    {"guid": "g1", "index": 1, "documentName": "Armchair 01", "fileName": "Armchair 01.gsm",
     "typeId": "Object"},
    {"guid": "g2", "index": 2, "documentName": "Chair 01", "fileName": "Chair 01.gsm",
     "typeId": "Object"},
    {"guid": "g3", "index": 3, "documentName": "Chair Macro", "fileName": "Chair Macro.gsm",
     "typeId": "Macro"},
    {"guid": "g4", "index": 4, "documentName": "Lamp 01", "fileName": "Lamp 01.gsm",
     "typeId": "Lamp"},
]


def test_find_in_library_matches_by_name_and_skips_unplaceable_parts():
    found = objects.find_in_library(_Client(PARTS), "кресло")
    assert [row["name"] for row in found] == ["Armchair 01"]
    assert found[0]["typeId"] == "Object" and found[0]["fileName"] == "Armchair 01.gsm"
    assert [row["name"] for row in objects.find_in_library(_Client(PARTS), "стул")] == ["Chair 01"]
    assert [row["name"] for row in objects.find_in_library(_Client(PARTS), "лампа")] == ["Lamp 01"]
    assert objects.find_in_library(_Client(PARTS), "космический корабль") == []


def test_object_add_takes_the_project_library_first(models, archicad_with_libraries, monkeypatch):
    archicad_with_libraries["parts"] = PARTS

    def no_download(*args, **kwargs):  # noqa: ANN002
        raise AssertionError("the built-in chair must not be downloaded")

    monkeypatch.setattr(objects, "download", no_download)
    result = call("archicad_object_add", {"object": "кресло", "confirm": True})
    assert result["model"]["from"] == "library"
    assert result["model"]["libraryPart"] == "Armchair 01"
    assert result["element"]["guid"] == "aaaaaaaa-0000-4000-8000-000000000001"
    assert result["alternatives"] == [] and result["nextAttempt"] is None


def test_attempt_walks_from_the_library_to_the_catalogue(models, archicad_with_libraries):
    archicad_with_libraries["parts"] = PARTS[:1]  # one built-in armchair
    result = call("archicad_object_add", {"object": "кресло", "attempt": 1, "confirm": True})
    assert result["model"]["from"] == "catalog"
    assert result["model"]["name"] == "Armchair"
    assert result["nextAttempt"] == 2 and result["alternatives"] == ["Chair", "Sofa"]


def test_object_add_can_be_told_to_use_the_library_only(models, archicad_with_libraries):
    result = call("archicad_object_add", {"object": "кресло", "source": "library",
                                          "confirm": True})
    assert "В библиотеке проекта не нашлось" in result["error"]
    assert "source='external'" in result["error"]


def test_object_add_can_be_told_to_go_outside(models, archicad_with_libraries):
    archicad_with_libraries["parts"] = PARTS
    result = call("archicad_object_add", {"object": "кресло", "source": "external",
                                          "confirm": True})
    assert result["model"]["from"] == "catalog"
    assert result["model"]["name"] == "Armchair"


def test_object_add_rejects_an_unknown_source(models, archicad_with_libraries):
    result = call("archicad_object_add", {"object": "кресло", "source": "everywhere",
                                          "confirm": True})
    assert "auto, library, external" in result["error"]


# --------------------------------------------------------------------------- #
# The router
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("text", [
    "поставь кресло в гостиной", "добавь объект кресло", "добавь модель дивана",
    "поставь объект вазу", "мебель для спальни", "добавь торшер",
])
def test_object_requests_route_to_the_object_tool(text):
    plan = router.route(text)
    assert plan["path"] == "tool" and plan["name"] == "archicad_object_add", plan
    assert plan["score"] >= 1.0


@pytest.mark.parametrize("text,name", [
    ("построй стены комнаты 5 на 4 метра", "archicad_create_walls"),
    ("выведи Archicad на телевизор", "archicad_tv_stream"),
])
def test_object_hints_do_not_steal_other_tasks(text, name):
    assert router.route(text)["name"] == name
    assert router.route("поставь размеры на стены")["path"] == "clarify"
