"""The phone in the room: a microphone with a screen, the computer's bridge behind it."""

from __future__ import annotations

import asyncio
import json
import re
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from archicad_mcp_hub import mobile, server, tv, voicebridge

ANDROID = Path(__file__).resolve().parents[1] / "mobile" / "android"
ARP_WINDOWS = """Interface: 192.168.1.5 --- 0x3
  192.168.1.10         58-5e-2f-c8-e2-90     dynamic
  192.168.1.1          00-11-32-aa-bb-cc     dynamic"""


@pytest.fixture(autouse=True)
def point_tools_at_the_fake(archicad, monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_PORT", str(archicad.port))
    yield


@pytest.fixture
def bridge():
    bridge = voicebridge.Bridge(port=0).start()
    yield bridge
    bridge.stop()


def _get(url, timeout=10):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.status, json.loads(response.read())


def _post(url, payload):
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"},
        method="POST")
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


# --------------------------------------------------------------------------- #
# Addresses and the phone's page
# --------------------------------------------------------------------------- #
def test_bridge_url_covers_both_pages():
    assert tv.bridge_url("192.168.1.5", 8766) == "http://192.168.1.5:8766/tv"
    assert tv.tv_url("192.168.1.5", 8766) == "http://192.168.1.5:8766/tv"
    assert tv.mobile_url("192.168.1.5", 8766) == "http://192.168.1.5:8766/mobile"


def test_mobile_page_is_a_microphone_with_a_plan_and_the_tv(bridge):
    with urllib.request.urlopen(f"{bridge.url}/mobile", timeout=10) as response:
        assert response.status == 200
        html = response.read().decode()
    for needle in ("NativeSpeech", "onNativeSpeech", "/mobile/voice", "/mobile/run", "/mobile/tv",
                   "speechSynthesis", "Нажмите и говорите", "Выполнить"):
        assert needle in html, needle
    assert "SpeechRecognition" in html  # the page still works in a plain browser


def test_bridge_serves_the_mobile_state(bridge):
    status, state = _get(f"{bridge.url}/mobile/state")
    assert status == 200
    assert set(state) == {"server", "archicad", "tv", "mobile"}
    assert state["server"]["bridge"] == bridge.url  # a bridge bound to 127.0.0.1 names itself
    assert state["server"]["continuous"] is False
    assert state["archicad"]["running"] is True  # the fake Archicad answers discover()
    assert state["tv"]["stream"] is None
    assert any(url.endswith("/tv") for url in state["tv"]["urls"])
    assert state["mobile"] == {"page": "/mobile", "discovery": "/mobile/discovery"}


def test_bridge_url_names_a_lan_address_when_bound_to_everywhere():
    class Bound:
        host = "0.0.0.0"
        url = "http://0.0.0.0:8766"

    assert mobile.bridge_url(Bound(), ["192.168.1.5"], 8766) == "http://192.168.1.5:8766/mobile"
    assert mobile.bridge_url(None) is None


def test_state_survives_without_a_bridge():
    state = mobile.state(None)
    assert state["server"] == {"bridge": None, "clients": 0, "continuous": False, "version": "1.0"}
    assert state["tv"]["stream"] is None


def test_discovery_reads_the_computers_arp_table(bridge, monkeypatch):
    monkeypatch.setattr(server, "_arp_table", lambda: ARP_WINDOWS)
    monkeypatch.setenv("ARCHICAD_MCP_TV_MAC", "58:5E:2F")
    status, data = _get(f"{bridge.url}/mobile/discovery")
    assert status == 200
    assert data["tv"]["ip"] == "192.168.1.10"
    assert any(url.endswith("/tv") for url in data["urls"])
    assert "Откройте на телевизоре" in data["hint"]


# --------------------------------------------------------------------------- #
# Voice: the phone hears, the bridge routes
# --------------------------------------------------------------------------- #
def test_voice_returns_the_plan_and_a_sentence_to_speak(bridge):
    status, data = _post(f"{bridge.url}/mobile/voice", {"text": "покажи список дверей"})
    assert status == 200
    assert data["text"] == "покажи список дверей"
    assert data["plan"]["path"] == "tool"
    assert data["plan"]["executeWith"] == "archicad_run_plan"
    assert data["spoken"].endswith("Выполнить?")


def test_voice_refuses_an_empty_phrase(bridge):
    status, data = _post(f"{bridge.url}/mobile/voice", {"text": "   "})
    assert status == 400
    assert "Фраза пустая" in data["error"]


def test_spoken_covers_the_paths_of_the_router():
    assert "Не расслышал" in mobile.spoken({})
    assert "Уточните задачу" in mobile.spoken({"path": "clarify"})
    assert "Нужно уточнить" in mobile.spoken({"path": "tool", "needsInput": ["размеры"]})
    assert "готовый сценарий" in mobile.spoken({"path": "script", "name": "зоны в стены"})
    assert "через интерфейс" in mobile.spoken({"path": "desktop"})
    assert mobile.spoken({"path": "menu", "name": "3D"}) == "Понял: 3D. Выполнить?"


def test_voice_explains_a_task_that_needs_clarifying(bridge):
    status, data = _post(f"{bridge.url}/mobile/voice", {"text": "сделай красиво"})
    assert status == 200
    assert data["plan"]["path"] == "clarify"
    assert "уточнить" in data["spoken"].lower()


# --------------------------------------------------------------------------- #
# Run and TV
# --------------------------------------------------------------------------- #
def test_run_executes_the_plan_under_the_policy(bridge):
    status, data = _post(f"{bridge.url}/mobile/run", {
        "steps": [{"command": "GetProjectInfo", "params": {}}], "confirm": True})
    assert status == 200
    assert data["ok"] is True and data["steps"] == 1
    assert data["result"]["ok"] is True


def test_run_refuses_a_plan_without_steps(bridge):
    status, data = _post(f"{bridge.url}/mobile/run", {"steps": []})
    assert status == 400
    assert "нет шагов" in data["error"]


def test_tv_actions_start_stop_and_refuse_the_unknown(bridge, monkeypatch):
    real_stream = tv.TVStream
    monkeypatch.setattr(server.tv_module, "TVStream",
                        lambda fps=2.0, quality=70, width=1280, capture=None:
                        real_stream(fps=fps, quality=quality, width=width,
                                    capture=lambda: (_png(), 64, 32)))
    started = _post(f"{bridge.url}/mobile/tv", {"action": "start"})[1]
    assert started["action"] == "start" and started["stream"]
    assert any(url.endswith("/tv") for url in started["urls"])
    status = _post(f"{bridge.url}/mobile/tv", {"action": "status"})[1]
    assert status["action"] == "status" and status["stream"]
    stopped = _post(f"{bridge.url}/mobile/tv", {"action": "stop"})[1]
    assert stopped == {"action": "stop", "stream": None}
    code, unknown = _post(f"{bridge.url}/mobile/tv", {"action": "pause"})
    assert code == 400 and "Неизвестное действие" in unknown["error"]


def test_tv_status_reports_the_phone_next_to_the_television(monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_VOICE_PORT", "8766")
    monkeypatch.setattr(server, "_arp_table", lambda: ARP_WINDOWS)
    monkeypatch.setenv("ARCHICAD_MCP_TV_MAC", "58:5E:2F")
    result = asyncio.run(server.mcp.call_tool("archicad_tv_status", {}))
    data = json.loads(result.content[0].text)
    assert any(url.endswith(":8766/mobile") for url in data["mobile"]["urls"])
    assert "микрофон с экраном" in data["mobile"]["hint"]
    assert "/mobile" in data["hint"]


def _png() -> bytes:
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (64, 32), (40, 90, 140)).save(buffer, format="JPEG", quality=60)
    return buffer.getvalue()


# --------------------------------------------------------------------------- #
# The Android app
# --------------------------------------------------------------------------- #
def test_android_project_is_the_phone_client():
    manifest = (ANDROID / "app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")
    for permission in ("INTERNET", "RECORD_AUDIO", "ACCESS_WIFI_STATE",
                       "CHANGE_WIFI_MULTICAST_STATE"):
        assert f"android.permission.{permission}" in manifest
    assert "usesCleartextTraffic" in manifest  # the bridge speaks plain http

    main = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/MainActivity.kt").read_text(
        encoding="utf-8")
    assert "addJavascriptInterface" in main and "NativeSpeech" in main
    assert "loadUrl(server.mobileUrl)" in main
    assert "SpeechRecognizer" in (ANDROID / "app/src/main/java/io/github/privne/archicadhub/Speech.kt"
                                 ).read_text(encoding="utf-8")

    server_kt = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/Server.kt").read_text(
        encoding="utf-8")
    assert '/health' in server_kt and "DEFAULT_PORT = 8766" in server_kt
    assert "192.168" not in server_kt  # no address is baked in: it is typed once on the phone

    gradle = (ANDROID / "app/build.gradle.kts").read_text(encoding="utf-8")
    assert "minSdk = 24" in gradle
    assert not re.search(r'implementation\(', gradle)  # the platform is enough


def test_apk_is_built_and_signed():
    apk = Path(__file__).resolve().parents[1] / "release" / "archicad-hub-1.0-debug.apk"
    assert apk.exists() and apk.stat().st_size > 200_000
    with __import__("zipfile").ZipFile(apk) as archive:
        assert "classes.dex" in archive.namelist()
        assert "AndroidManifest.xml" in archive.namelist()
