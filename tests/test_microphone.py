"""An external microphone on the computer: DJI Mic Mini and the like, plus hands-free listening."""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request

import pytest

from archicad_mcp_hub import microphone, router, server, voice, voicebridge
from archicad_mcp_hub.microphone import MicrophoneError

WINDOWS_JSON = json.dumps([
    {"FriendlyName": "Microphone (DJI Mic Mini)", "InstanceId": "SWD\\\\MMDEVAPI\\\\{0.0.1.00000000}",
     "Status": "OK"},
    {"FriendlyName": "Speakers (Realtek(R) Audio)", "InstanceId": "SWD\\\\MMDEVAPI\\\\{0.0.0.00000000}",
     "Status": "OK"},
    {"FriendlyName": "Microphone (Realtek(R) Audio)", "InstanceId": "SWD\\\\MMDEVAPI\\\\{0.0.1.00000001}",
     "Status": "OK"},
])
ARECORD = """**** List of CAPTURE Hardware Devices ****
card 1: Mic [USB Audio Device], device 0: USB Audio [USB Audio]
  Subdevices: 1/1
card 2: DJI [DJI Mic Mini], device 0: USB Audio [USB Audio]
  Subdevices: 0/1"""


def _payload(result):
    data = getattr(result, "structured_content", None)
    if data is not None:
        return data
    return json.loads(result.content[0].text)


def call(name, arguments=None):
    try:
        return _payload(asyncio.run(server.mcp.call_tool(name, arguments or {})))
    except Exception as exc:  # the tool reports its own errors as JSON
        return {"error": str(exc)}


def _post(url, payload):
    request = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                    headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def _event(response):
    """The next SSE event of an open page, skipping keep-alive lines."""
    while True:
        line = response.readline().decode("utf-8")
        if not line:
            raise AssertionError("the SSE stream closed")
        if line.startswith("data: "):
            return json.loads(line[len("data: "):])
        if line.startswith(":") or not line.strip():
            continue
        raise AssertionError(f"unexpected SSE line: {line!r}")


def _get(url):
    with urllib.request.urlopen(url, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


@pytest.fixture
def bridge():
    bridge = voicebridge.Bridge(port=0).start()
    yield bridge
    bridge.stop()


@pytest.fixture(autouse=True)
def no_leftover_bridge(monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_VOICE_PORT", "0")
    yield
    voice.stop_bridge()


# --------------------------------------------------------------------------- #
# Reading the devices of the operating system
# --------------------------------------------------------------------------- #
def test_windows_devices_are_split_into_capture_and_render():
    devices = microphone.parse_windows_devices(WINDOWS_JSON)
    assert [item["name"] for item in devices] == [
        "Microphone (DJI Mic Mini)", "Speakers (Realtek(R) Audio)", "Microphone (Realtek(R) Audio)"]
    assert [item["kind"] for item in devices] == ["capture", "render", "capture"]
    assert devices[0]["id"].startswith("SWD") and devices[0]["status"] == "OK"


def test_a_single_windows_device_is_not_a_list():
    devices = microphone.parse_windows_devices(
        json.dumps({"FriendlyName": "Microphone (DJI Mic Mini)", "InstanceId": "x", "Status": "OK"}))
    assert len(devices) == 1 and devices[0]["kind"] == "capture"


def test_broken_json_is_an_empty_list():
    assert microphone.parse_windows_devices("not json") == []
    assert microphone.parse_windows_devices("") == []


def test_linux_devices():
    devices = microphone.parse_linux_devices(ARECORD)
    assert [(item["name"], item["id"], item["kind"]) for item in devices] == [
        ("Mic", "card1", "capture"), ("DJI", "card2", "capture")]
    assert devices[1]["description"] == "DJI Mic Mini"


def test_kind_of_tells_a_microphone_from_speakers():
    assert microphone.kind_of("Microphone (DJI Mic Mini)") == "capture"
    assert microphone.kind_of("CABLE Output (VB-Audio Virtual Cable)") == "render"
    assert microphone.kind_of("Digital Audio (HDMI)") == "unknown"
    assert microphone.kind_of("Speakers (Realtek(R) Audio)") == "render"
    assert microphone.kind_of("") == "unknown"


def test_list_devices_on_windows(monkeypatch):
    monkeypatch.setattr(microphone.os, "name", "nt")
    monkeypatch.setattr(microphone, "_run", lambda command, timeout=20.0: (0, WINDOWS_JSON))
    found = microphone.list_devices()
    assert found["source"] == "windows"
    assert [item["name"] for item in found["capture"]] == [
        "Microphone (DJI Mic Mini)", "Microphone (Realtek(R) Audio)"]  # capture first
    assert found["note"] is None
    assert "Get-PnpDevice -Class AudioEndpoint -PresentOnly" in " ".join(microphone.WINDOWS_DEVICES)


def test_list_devices_on_windows_without_endpoints(monkeypatch):
    monkeypatch.setattr(microphone.os, "name", "nt")
    monkeypatch.setattr(microphone, "_run", lambda command, timeout=20.0: (1, "nope"))
    found = microphone.list_devices()
    assert found["devices"] == [] and "ms-settings:sound" in found["note"]


def test_list_devices_on_linux(monkeypatch):
    monkeypatch.setattr(microphone.os, "name", "posix")
    monkeypatch.setattr(microphone, "_has", lambda program: True)
    monkeypatch.setattr(microphone, "_run", lambda command, timeout=20.0: (0, ARECORD))
    found = microphone.list_devices()
    assert found["source"] == "arecord"
    assert len(found["capture"]) == 2 and found["note"] is None


def test_list_devices_on_a_system_without_tools(monkeypatch):
    monkeypatch.setattr(microphone.os, "name", "posix")
    monkeypatch.setattr(microphone, "_has", lambda program: False)
    found = microphone.list_devices()
    assert found == {"devices": [], "source": None, "capture": [], "note": found["note"]}
    assert "страница" in found["note"]  # the page still reports its own devices


# --------------------------------------------------------------------------- #
# Choosing the microphone
# --------------------------------------------------------------------------- #
DEVICES = [
    {"name": "Microphone (DJI Mic Mini)", "id": "a", "status": "OK", "kind": "capture"},
    {"name": "Speakers (Realtek(R) Audio)", "id": "b", "status": "OK", "kind": "render"},
    {"name": "Microphone (Realtek(R) Audio)", "id": "c", "status": "OK", "kind": "capture"},
]


def test_match_by_substring_ignoring_case():
    found = microphone.match_device(DEVICES, "dji")
    assert found["device"]["name"] == "Microphone (DJI Mic Mini)"
    assert found["how"] == "substring"
    assert microphone.match_device(DEVICES, "MIC MINI")["device"]["id"] == "a"


def test_match_never_returns_speakers():
    assert microphone.match_device(DEVICES, "")["device"]["id"] == "a"
    with pytest.raises(MicrophoneError):
        microphone.match_device(DEVICES, "speakers")


def test_match_by_closest_name():
    found = microphone.match_device(DEVICES, "DJI Mic Mnii")
    assert found["device"]["id"] == "a" and found["how"] == "closest name"


def test_match_reports_what_is_available():
    with pytest.raises(MicrophoneError) as caught:
        microphone.match_device(DEVICES, "sennheiser")
    assert "DJI Mic Mini" in str(caught.value) and "нет" not in str(caught.value)
    with pytest.raises(MicrophoneError) as caught:
        microphone.match_device([], "dji")
    assert "нет устройств записи" in str(caught.value)


def test_open_sound_settings_on_windows(monkeypatch):
    monkeypatch.setattr(microphone.os, "name", "nt")
    monkeypatch.setattr(microphone, "_run", lambda command, timeout=20.0: (0, ""))
    opened = microphone.open_sound_settings()
    assert opened["ok"] is True
    assert opened["command"] == "explorer.exe ms-settings:sound"
    assert "Звук → Ввод" in opened["note"]


def test_open_sound_settings_elsewhere(monkeypatch):
    monkeypatch.setattr(microphone.os, "name", "posix")
    opened = microphone.open_sound_settings()
    assert opened["ok"] is False and opened["command"] is None
    assert "вручную" in opened["note"]


def test_listening_note_is_honest_about_the_default_device():
    assert "по умолчанию" in microphone.listening_note("Microphone (DJI Mic Mini)")
    assert "уровень" in microphone.listening_note("")
    assert "по умолчанию" in microphone.listening_note("")


# --------------------------------------------------------------------------- #
# The bridge: the page reports devices and levels, the agent switches hands-free
# --------------------------------------------------------------------------- #
def test_page_devices_are_kept_with_levels(bridge):
    empty = _get(f"{bridge.url}/devices")
    assert empty == {"devices": []}
    health = _get(f"{bridge.url}/health")
    assert health["continuous"] is False and health["devices"] == []

    _post(f"{bridge.url}/devices", {"devices": [
        {"deviceId": "dji", "label": "Microphone (DJI Mic Mini)", "kind": "capture", "level": None},
        {"deviceId": "realtek", "label": "Microphone (Realtek(R) Audio)", "kind": "capture",
         "level": 4}]})
    _post(f"{bridge.url}/devices", {"devices": [{"deviceId": "dji", "level": 37}]})

    devices = _get(f"{bridge.url}/devices")["devices"]
    assert devices == [
        {"deviceId": "dji", "label": "Microphone (DJI Mic Mini)", "kind": "capture", "level": 37},
        {"deviceId": "realtek", "label": "Microphone (Realtek(R) Audio)", "kind": "capture",
         "level": 4}]
    state = _get(f"{bridge.url}/tv/state")
    assert state["continuous"] is False and state["deviceId"] is None
    assert len(state["devices"]) == 2


def test_devices_report_ignores_rubbish(bridge):
    _post(f"{bridge.url}/devices", {"devices": [{"deviceId": "dji", "level": 12}, "junk",
                                                {"label": ""}, None]})
    assert _get(f"{bridge.url}/devices")["devices"] == [
        {"deviceId": "dji", "label": "dji", "kind": "capture", "level": 12}]


def test_handsfree_switch_is_published_to_the_page(bridge):
    response = urllib.request.urlopen(f"{bridge.url}/events", timeout=5)
    try:
        assert response.readline() == b": connected\n"
        result = _post(f"{bridge.url}/tv/continuous", {"on": True, "deviceId": "dji"})
        assert result == {"continuous": True, "deviceId": "dji", "clients": 1}
        assert _event(response) == {"type": "continuous", "on": True, "deviceId": "dji"}
        assert _get(f"{bridge.url}/tv/state")["continuous"] is True
        assert _get(f"{bridge.url}/health")["continuous"] is True
    finally:
        response.close()

    off = _post(f"{bridge.url}/tv/continuous", {"on": False})
    assert off["continuous"] is False and off["deviceId"] is None
    assert _get(f"{bridge.url}/health")["continuous"] is False


def test_voice_module_reads_devices_and_switches_handsfree(bridge):
    voice._active_url = bridge.url
    try:
        assert voice.devices() == []
        _post(f"{bridge.url}/devices", {"devices": [{"deviceId": "dji", "label": "DJI Mic Mini",
                                                     "level": 18}]})
        assert voice.devices()[0]["level"] == 18
        switched = voice.continuous(True, "dji")
        assert switched["continuous"] is True and switched["deviceId"] == "dji"
        assert voice.status()["continuous"] is True
        assert voice.continuous(False)["continuous"] is False
    finally:
        voice._active_url = None


def test_page_offers_the_microphone_and_handsfree(bridge):
    with urllib.request.urlopen(f"{bridge.url}/", timeout=5) as response:
        html = response.read().decode("utf-8")
    assert 'id="mic"' in html and 'id="level"' in html and 'id="handsfree"' in html
    assert "refreshDevices" in html and "AnalyserNode" not in html  # the meter, not the word
    assert "createAnalyser" in html and "Без рук" in html
    assert "по умолчанию" in html  # honest: recognition follows the OS default


# --------------------------------------------------------------------------- #
# The tools
# --------------------------------------------------------------------------- #
def test_microphone_tool_lists_and_matches(monkeypatch):
    monkeypatch.setattr(microphone.os, "name", "nt")
    monkeypatch.setattr(microphone, "_run", lambda command, timeout=20.0: (0, WINDOWS_JSON))
    monkeypatch.setattr(server.voice_module, "devices", lambda: [
        {"deviceId": "dji", "label": "Microphone (DJI Mic Mini)", "level": 21}])
    result = call("archicad_voice_microphone", {"device": "dji"})
    assert result["chosen"]["name"] == "Microphone (DJI Mic Mini)"
    assert result["matchedBy"] == "substring"
    assert result["source"] == "windows"
    assert len(result["capture"]) == 2  # the speakers are not offered as a microphone
    assert result["pageDevices"][0]["level"] == 21
    assert "по умолчанию" in result["note"]
    assert result["settings"] is None


def test_microphone_tool_opens_the_sound_settings(monkeypatch):
    monkeypatch.setattr(microphone.os, "name", "nt")
    monkeypatch.setattr(microphone, "_run", lambda command, timeout=20.0: (0, WINDOWS_JSON))
    result = call("archicad_voice_microphone", {"device": "", "open_settings": True})
    assert result["settings"]["command"] == "explorer.exe ms-settings:sound"
    assert result["chosen"]["kind"] == "capture"


def test_microphone_tool_reports_an_unknown_name(monkeypatch):
    monkeypatch.setattr(microphone, "list_devices", lambda: {
        "devices": DEVICES, "source": "windows", "capture": DEVICES[::2], "note": None})
    monkeypatch.setattr(server.voice_module, "devices", lambda: [])
    result = call("archicad_voice_microphone", {"device": "sennheiser"})
    assert result["chosen"] is None
    assert "не найден" in result["note"] and "DJI" in result["note"]


def test_handsfree_tool_start_and_stop(bridge, monkeypatch):
    monkeypatch.setattr(voice, "ensure_bridge", lambda: bridge.url)
    monkeypatch.setattr(voice, "_active_url", bridge.url, raising=False)
    monkeypatch.setattr(microphone, "list_devices", lambda: {
        "devices": DEVICES, "source": "windows", "capture": DEVICES[::2], "note": None})
    result = call("archicad_voice_handsfree", {"action": "start", "device": "dji",
                                               "timeout_s": 0.1})
    assert result["action"] == "start" and result["continuous"] is True
    assert result["microphone"]["name"] == "Microphone (DJI Mic Mini)"
    assert result["firstPhrase"] is None  # nobody spoke: the wait is honest, not a failure
    assert "archicad_voice_handsfree(action='stop')" in result["note"]

    stopped = call("archicad_voice_handsfree", {"action": "stop"})
    assert stopped["continuous"] is False
    assert "по нажатию" in stopped["note"]


def test_handsfree_tool_status_starts_nothing(monkeypatch):
    monkeypatch.setattr(voice, "_bridge", None)
    monkeypatch.setattr(voice, "_active_url", None)
    monkeypatch.setattr(voice, "ensure_bridge", lambda: pytest.fail("status must not start a bridge"))
    result = call("archicad_voice_handsfree", {"action": "status"})
    assert result["action"] == "status" and result["continuous"] is False
    assert "выключен" in result["note"]


def test_handsfree_tool_rejects_an_unknown_action():
    result = call("archicad_voice_handsfree", {"action": "louder"})
    assert "start, stop, status" in result["error"]


def test_handsfree_tool_names_a_missing_microphone(monkeypatch):
    monkeypatch.setattr(voice, "ensure_bridge", lambda: "http://127.0.0.1:1")
    monkeypatch.setattr(voice, "continuous", lambda on, device_id="": pytest.fail("must not switch"))
    monkeypatch.setattr(microphone, "list_devices", lambda: {
        "devices": DEVICES, "source": "windows", "capture": DEVICES[::2], "note": None})
    result = call("archicad_voice_handsfree", {"action": "start", "device": "rode"})
    assert "не найден" in result["error"]


def test_tv_status_carries_the_microphone_block(bridge):
    voice._bridge = bridge
    try:
        result = call("archicad_tv_status")
        assert result["microphone"]["continuous"] is False
        assert result["microphone"]["devices"] == []
        assert "в компьютер" in result["microphone"]["hint"]
    finally:
        voice._bridge = None


def test_tools_are_registered():
    names = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
    assert {"archicad_voice_microphone", "archicad_voice_handsfree"} <= names


# --------------------------------------------------------------------------- #
# The router
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("text,expected", [
    ("включи без рук", "archicad_voice_handsfree"),
    ("включи безрукавный режим", "archicad_voice_handsfree"),
    ("слушай комнату без нажатий", "archicad_voice_handsfree"),
    ("hands-free режим", "archicad_voice_handsfree"),
    ("какой микрофон слышит комнату", "archicad_voice_microphone"),
    ("выбери микрофон dji", "archicad_voice_microphone"),
    ("настрой микрофон DJI Mic Mini", "archicad_voice_microphone"),
    ("уровень микрофона", "archicad_voice_microphone"),
])
def test_voice_requests_route_to_the_voice_tools(text, expected):
    plan = router.route(text)
    assert plan["path"] == "tool" and plan["name"] == expected, plan
    assert plan["score"] >= 1.0


def test_the_microphone_request_is_not_a_project_task():
    plan = router.route("включи микрофон без рук")
    assert plan["name"] == "archicad_voice_handsfree"
    plan = router.route("покажи 3D")
    assert plan["name"] != "archicad_voice_microphone"


def test_other_requests_keep_their_routes():
    assert router.route("построй стены комнаты 5 на 4 метра")["name"] == "archicad_create_walls"
    assert router.route("выведи Archicad на телевизор")["name"] == "archicad_tv_stream"
    assert router.route("сделай красиво")["path"] == "clarify"
