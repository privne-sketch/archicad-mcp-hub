"""The phone in the room: a microphone, a chat with the agent, and the TV behind it."""

from __future__ import annotations

import asyncio
import json
import re
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest

from archicad_mcp_hub import mobile, server, setup, tv, voicebridge

ANDROID = Path(__file__).resolve().parents[1] / "mobile" / "android"
APK = Path(__file__).resolve().parents[1] / "release" / "archicad-hub-1.0-debug.apk"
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


def _get(url, timeout=10, host=None):
    request = urllib.request.Request(url)
    if host:
        request.add_header("Host", host)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, json.loads(response.read())


def _post(url, payload, timeout=15):
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"},
        method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


# --------------------------------------------------------------------------- #
# Addresses: the bridge may be far away
# --------------------------------------------------------------------------- #
def test_bridge_url_covers_both_pages():
    assert tv.bridge_url("192.168.1.5", 8766) == "http://192.168.1.5:8766/tv"
    assert tv.tv_url("192.168.1.5", 8766) == "http://192.168.1.5:8766/tv"
    assert tv.mobile_url("192.168.1.5", 8766) == "http://192.168.1.5:8766/mobile"


def test_bridge_url_names_a_lan_address_when_bound_to_everywhere():
    class Bound:
        host = "0.0.0.0"
        url = "http://0.0.0.0:8766"

    assert mobile.bridge_url(Bound(), ["192.168.1.5"], 8766) == "http://192.168.1.5:8766/mobile"
    assert mobile.bridge_url(None) is None


def test_state_survives_without_a_bridge():
    state = mobile.state(None)
    assert state["server"] == {"bridge": None, "host": None, "clients": 0,
                               "continuous": False, "version": "2.0"}
    assert state["agent"] == {"listening": False, "secondsAgo": None}
    assert state["tv"]["stream"] is None


def test_state_uses_the_address_the_phone_came_from(bridge):
    """A bridge in another country must hand out the address the room can reach."""
    status, state = _get(f"{bridge.url}/mobile/state", host="203.0.113.10:8766")
    assert status == 200
    assert state["server"]["host"] == "203.0.113.10:8766"
    assert state["tv"]["urls"] == ["http://203.0.113.10:8766/tv"]


def test_discovery_builds_the_tv_page_from_the_phone_address(bridge, monkeypatch):
    monkeypatch.setattr(server, "_arp_table", lambda: ARP_WINDOWS)
    monkeypatch.setenv("ARCHICAD_MCP_TV_MAC", "58:5E:2F")
    status, data = _get(f"{bridge.url}/mobile/discovery", host="archicad.example:8766")
    assert status == 200
    assert data["urls"] == ["http://archicad.example:8766/tv"]
    assert data["mobileUrls"] == ["http://archicad.example:8766/mobile"]
    assert "Откройте на телевизоре" in data["hint"]


def test_discovery_still_reads_the_computers_arp_table(bridge, monkeypatch):
    monkeypatch.setattr(server, "_arp_table", lambda: ARP_WINDOWS)
    monkeypatch.setenv("ARCHICAD_MCP_TV_MAC", "58:5E:2F")
    status, data = _get(f"{bridge.url}/mobile/discovery")
    assert data["tv"]["ip"] == "192.168.1.10"
    assert data["mac"] == "58:5E:2F"


# --------------------------------------------------------------------------- #
# The page: a chat in black and gold
# --------------------------------------------------------------------------- #
def test_page_is_a_chat_with_a_microphone_and_a_voice_picker(bridge):
    html = mobile.page()
    assert html.count("data:font/woff2;base64") == 2  # the typeface travels with the page
    assert "--gold: #d4af37" in html and "font-family: \"Play\"" in html
    for needle in ('id="chat"', 'id="voice"', 'id="mic"', "/mobile/chat", "/mobile/voice",
                   "/mobile/run", "/mobile/tv", 'new EventSource("/events")',
                   "Напишите агенту", "Выполнить", "archicad.voice", "onNativeSpeech"):
        assert needle in html, needle
    assert "speak(message.text)" in html  # the agent's answer is spoken and shown


def test_page_is_served_with_its_fonts(bridge):
    with urllib.request.urlopen(f"{bridge.url}/mobile", timeout=10) as response:
        html = response.read().decode()
    assert response.status == 200
    assert "Play" in html and "data:font/woff2;base64" in html


# --------------------------------------------------------------------------- #
# Chat and voice: two doors into one conversation
# --------------------------------------------------------------------------- #
def test_chat_queues_the_phrase_for_the_agent_and_tells_the_pages(bridge):
    status, data = _post(f"{bridge.url}/mobile/chat", {"text": "поставь кресло у окна",
                                                       "client": "phone-1"})
    assert status == 200
    assert data["ok"] and data["queued"] and data["text"] == "поставь кресло у окна"
    assert data["agent"] is False and "archicad_voice_task" in data["note"]
    assert bridge.next_transcript(timeout=0.2) == "поставь кресло у окна"


def test_chat_refuses_an_empty_message(bridge):
    status, data = _post(f"{bridge.url}/mobile/chat", {"text": "   "})
    assert status == 400
    assert "Сообщение пустое" in data["error"]


def test_voice_routes_the_phrase_without_an_agent(bridge):
    status, data = _post(f"{bridge.url}/mobile/voice", {"text": "покажи список дверей"})
    assert status == 200
    assert data["plan"]["path"] == "tool"
    assert data["plan"]["executeWith"] == "archicad_run_plan"
    assert data["spoken"].endswith("Выполнить?")


def test_agent_is_listening_after_a_poll(bridge):
    assert mobile.agent_listening(bridge) is False
    bridge.next_transcript(timeout=0.05)
    assert mobile.agent_listening(bridge) is True
    status, state = _get(f"{bridge.url}/mobile/state")
    assert state["agent"]["listening"] is True and state["agent"]["secondsAgo"] < 5


def test_spoken_covers_the_paths_of_the_router():
    assert "Не расслышал" in mobile.spoken({})
    assert "Уточните задачу" in mobile.spoken({"path": "clarify"})
    assert "Нужно уточнить" in mobile.spoken({"path": "tool", "needsInput": ["размеры"]})
    assert "готовый сценарий" in mobile.spoken({"path": "script", "name": "зоны в стены"})
    assert "через интерфейс" in mobile.spoken({"path": "desktop"})
    assert mobile.spoken({"path": "menu", "name": "3D"}) == "Понял: 3D. Выполнить?"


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


def test_tv_status_reports_the_phone_and_honours_a_public_address(monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_VOICE_PORT", "8766")
    monkeypatch.setattr(server, "_arp_table", lambda: ARP_WINDOWS)
    monkeypatch.setenv("ARCHICAD_MCP_TV_MAC", "58:5E:2F")
    result = asyncio.run(server.mcp.call_tool("archicad_tv_status", {}))
    data = json.loads(result.content[0].text)
    assert any(url.endswith(":8766/mobile") for url in data["mobile"]["urls"])
    assert "микрофон с экраном" in data["mobile"]["hint"]
    assert "/mobile" in data["hint"]

    monkeypatch.setenv("ARCHICAD_MCP_PUBLIC_HOST", "203.0.113.10")
    result = asyncio.run(server.mcp.call_tool("archicad_tv_status", {}))
    data = json.loads(result.content[0].text)
    assert data["mobile"]["urls"][0] == "http://203.0.113.10:8766/mobile"
    assert data["bridge"]["tvUrls"][0] == "http://203.0.113.10:8766/tv"


def test_setup_writes_the_bridge_into_the_client_env(monkeypatch):
    monkeypatch.delenv("ARCHICAD_MCP_BRIDGE", raising=False)
    assert "ARCHICAD_MCP_BRIDGE" not in setup.server_env()
    monkeypatch.setenv("ARCHICAD_MCP_BRIDGE", "auto")
    monkeypatch.setenv("ARCHICAD_MCP_PUBLIC_HOST", "203.0.113.10")
    assert setup.server_env()["ARCHICAD_MCP_BRIDGE"] == "auto"
    assert setup.server_env()["ARCHICAD_MCP_PUBLIC_HOST"] == "203.0.113.10"


# --------------------------------------------------------------------------- #
# The door: a code typed once on the phone
# --------------------------------------------------------------------------- #
@pytest.fixture
def locked_bridge():
    """A bridge that asks for a code, reached the way a phone reaches it - not from loopback."""
    address = tv.lan_addresses()
    if not address:
        pytest.skip("no LAN address in this environment")
    bridge = voicebridge.Bridge(host="0.0.0.0", port=0, code="Room-Code-42").start()
    yield bridge, f"http://{address[0]}:{bridge.port}"
    bridge.stop()


def _remote_get(base, path, cookie=""):
    request = urllib.request.Request(base + path, headers={"Cookie": cookie} if cookie else {})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            body = response.read()
            return response.status, body if path in ("/mobile", "/tv") else json.loads(body)
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def _remote_post(base, path, payload, cookie=""):
    request = urllib.request.Request(
        base + path, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **({"Cookie": cookie} if cookie else {})})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read()), response.headers.get("Set-Cookie")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read()), None


def test_the_bridge_asks_for_a_code_and_opens_only_its_pages(locked_bridge):
    bridge, base = locked_bridge
    assert bridge.auth_required() is True
    assert _remote_get(base, "/health")[1]["auth"] is True          # the door is visible
    assert _remote_get(base, "/mobile")[0] == 200                    # the page can ask
    assert _remote_get(base, "/tv")[0] == 200                        # so can the television
    assert _remote_get(base, "/mobile/state")[0] == 401
    assert _remote_post(base, "/mobile/chat", {"text": "привет"})[0] == 401


def test_the_code_opens_the_door_and_logout_closes_it(locked_bridge):
    bridge, base = locked_bridge
    assert _remote_post(base, "/mobile/login", {"code": "nope"})[0] == 401
    status, data, cookie = _remote_post(base, "/mobile/login", {"code": "Room-Code-42"})
    assert status == 200 and data["ok"] and data["required"]
    token = (cookie or "").split(";")[0]
    assert token.startswith("archicad_session=")
    assert _remote_get(base, "/mobile/state", token)[0] == 200
    assert _remote_post(base, "/mobile/logout", {}, token)[0] == 200
    assert _remote_get(base, "/mobile/state", token)[0] == 401


def test_a_pairing_link_opens_the_door_once(locked_bridge):
    bridge, base = locked_bridge
    _, _, cookie = _remote_post(base, "/mobile/login", {"code": "Room-Code-42"})
    token = (cookie or "").split(";")[0]
    status, data, _ = _remote_post(base, "/mobile/pair", {}, token)
    assert status == 200 and data["path"].startswith("/tv?code=")
    pair = data["token"]
    assert _remote_post(base, "/mobile/login", {"token": pair})[0] == 200
    assert _remote_post(base, "/mobile/login", {"token": pair})[0] == 401  # single use


def test_too_many_wrong_codes_lock_the_door_for_a_while(locked_bridge):
    bridge, base = locked_bridge
    for _ in range(5):
        assert _remote_post(base, "/mobile/login", {"code": "wrong"})[0] == 401
    status, data, _ = _remote_post(base, "/mobile/login", {"code": "Room-Code-42"})
    assert status == 429 and "попыток" in data["error"]


def test_without_a_code_the_bridge_has_no_door():
    bridge = voicebridge.Bridge(port=0).start()
    try:
        assert bridge.auth_required() is False
        assert bridge.login("")["required"] is False
        assert bridge.status()["auth"] is False
    finally:
        bridge.stop()


def test_the_code_is_kept_out_of_the_repository(tmp_path, monkeypatch):
    monkeypatch.setattr(voicebridge, "CODE_FILE", tmp_path / "bridge.code")
    saved = voicebridge.save_bridge_code("  Room-Code-42  ")
    assert saved.read_text(encoding="utf-8").strip() == "Room-Code-42"
    monkeypatch.delenv("ARCHICAD_MCP_BRIDGE_CODE", raising=False)
    assert voicebridge.bridge_code() == "Room-Code-42"
    monkeypatch.setenv("ARCHICAD_MCP_BRIDGE_CODE", "From-Env")
    assert voicebridge.bridge_code() == "From-Env"


def test_the_page_has_the_gate_the_modes_and_the_settings():
    html = mobile.page()
    for needle in ('id="gate"', 'id="code"', "/mobile/login", "/mobile/logout",
                   'id="modeVoice"', 'id="modeType"', "Печатать", "Голосовой режим",
                   'id="serverSettings"', 'id="wifiSettings"', 'id="findTv"',
                   'id="pair"', "Ссылка для телевизора", "NativeApp"):
        assert needle in html, needle
    assert "mode !== \"voice\"" in html  # «Печатать» silences the answers


def test_the_television_page_boots_from_a_pairing_link():
    page = tv.tv_page()
    assert "pairToken" in page and "/mobile/login" in page and "location.reload()" in page


def test_the_app_opens_the_phone_settings_for_the_page():
    source = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/NativeApp.kt").read_text(
        encoding="utf-8")
    for needle in ("openWifiSettings", "openServerSettings", "fun copy(", "fun findTv(",
                   "ACTION_WIFI_SETTINGS"):
        assert needle in source, needle
    main = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/MainActivity.kt").read_text(
        encoding="utf-8")
    assert 'addJavascriptInterface(NativeApp(this), "NativeApp")' in main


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

    gradle = (ANDROID / "app/build.gradle.kts").read_text(encoding="utf-8")
    assert "minSdk = 24" in gradle
    assert not re.search(r'implementation\(', gradle)  # the platform is enough


def test_server_address_accepts_a_static_ip_a_domain_and_https():
    """The desk is in another country: the address is typed once, in any of three shapes."""
    source = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/Server.kt").read_text(
        encoding="utf-8")
    assert "https" in source and "DEFAULT_PORT = 8766" in source
    assert "substringAfter(\"://\")" in source  # a full URL is accepted
    assert "203.0.113.10" not in source  # no address is baked into the app


def test_app_offers_the_phone_voices_and_remembers_the_choice():
    tts = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/Tts.kt").read_text(
        encoding="utf-8")
    for needle in ("fun voices()", "fun setVoice(", "putString(\"voice\"",
                   "sortedWith(compareByDescending", "isNetworkConnectionRequired"):
        assert needle in tts, needle
    bridge = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/NativeBridge.kt"
              ).read_text(encoding="utf-8")
    assert "fun voices(): String" in bridge and "JSONArray" in bridge
    assert "fun setVoice(name: String)" in bridge


def test_apk_is_built_and_carries_the_chat_page():
    assert APK.exists() and APK.stat().st_size > 200_000
    with zipfile.ZipFile(APK) as archive:
        names = archive.namelist()
        dex = archive.read("classes.dex").decode("utf-8", "ignore")
    assert "classes.dex" in names and "AndroidManifest.xml" in names
    assert "setVoice" in dex and "voices" in dex
