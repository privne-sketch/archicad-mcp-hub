"""The phone in the room: a microphone, a chat with the agent, and the TV behind it."""

from __future__ import annotations

import asyncio
import json
import re
import ssl
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from archicad_mcp_hub import mobile, server, setup, tv, voicebridge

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
    assert 'addJavascriptInterface(nativeApp, "NativeApp")' in main
    assert "fun setDemo(active: Boolean)" in (ANDROID / "app/src/main/java/io/github/"
                                              "privne/archicadhub/NativeApp.kt"
                                              ).read_text(encoding="utf-8")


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
    assert "server.mobileUrl" in main and "android_asset/demo.html" in main
    assert "SpeechRecognizer" in (ANDROID / "app/src/main/java/io/github/privne/archicadhub/Speech.kt"
                                 ).read_text(encoding="utf-8")

    gradle = (ANDROID / "app/build.gradle.kts").read_text(encoding="utf-8")
    assert "minSdk = 24" in gradle
    # The platform is enough for everything but the voice: one local jar, no Maven coordinates.
    assert gradle.count("implementation(") == 1 and "sherpa-onnx.jar" in gradle
    assert not re.search(r'implementation\(\s*["\']', gradle)


def test_server_address_accepts_a_static_ip_a_domain_and_https():
    """The desk is in another country: the address is typed once, in any of three shapes."""
    source = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/Server.kt").read_text(
        encoding="utf-8")
    assert "https" in source and "DEFAULT_PORT = 8766" in source
    assert "substringAfter(\"://\")" in source  # a full URL is accepted
    assert "203.0.113.10" not in source  # no address is baked into the app


def test_the_app_keeps_the_chosen_answering_voice():
    tts = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/Tts.kt").read_text(
        encoding="utf-8")
    for needle in ('getString("voice_slot", "female")', 'putString("voice_slot"',
                   "NeuralTts.speak(", "NeuralTts.prepare(", "fun setSlot(", "fun setRate(",
                   "TextToSpeech(", "fun engine(): String"):
        assert needle in tts, needle
    bridge = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/NativeBridge.kt"
              ).read_text(encoding="utf-8")
    for needle in ("fun slot(): String", "fun setSlot(slot: String)", "fun setRate(",
                   "fun tuning(): String", 'put("engine"'):
        assert needle in bridge, needle
    assert "fun voices()" not in bridge and "setPitch" not in bridge


def test_the_app_binary_is_not_shipped():
    """The repository carries sources and a build script, never the APK itself."""
    ignore = (Path(__file__).resolve().parents[1] / ".gitignore").read_text(encoding="utf-8")
    assert "release/*.apk" in ignore
    assert not list((Path(__file__).resolve().parents[1] / "release").glob("*.apk"))
    assert (ANDROID / "build.sh").exists() or (ANDROID.parent / "build.sh").exists()


# --------------------------------------------------------------------------- #
# Demo: the application can be tried before there is a server
# --------------------------------------------------------------------------- #
def _raw(base, path, method="GET", payload=None, headers=None, json_body=True):
    """One request with the headers kept: security lives in the headers."""
    body = None
    if payload is not None:
        body = json.dumps(payload).encode() if json_body else payload
    request = urllib.request.Request(base + path, data=body, method=method)
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    if payload is not None and json_body and "Content-Type" not in (headers or {}):
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read(), response.headers
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.headers


def test_the_page_can_be_tried_without_a_server():
    """Demo mode is a switch in the settings, and it answers everything itself."""
    html = mobile.page()
    for needle in ('id="demoToggle"', "Демо-режим: выкл", 'id="demoTv"', "Тест на телевизор",
                   'id="demoNote"', 'id="testcard"', "Тестовый сигнал",
                   "demoGet", "demoPost", "demo=1", "startDemoTv", "stopDemoTv",
                   "demoTvStatus", "Сам телевизор ничего не включит", "testcardAlt"):
        assert needle in html, needle
    # without the switch the page still talks to the bridge
    assert 'if (demo.on) return demoGet(url);' in html
    assert 'if (demo.on) return demoPost(url, body);' in html


def test_the_page_shipped_with_the_app_is_the_servers_page():
    """One page, two homes: the APK bundles exactly what the bridge serves."""
    asset = ANDROID / "app/src/main/assets/demo.html"
    assert asset.read_text(encoding="utf-8") == mobile.page()


def test_the_television_gets_a_test_card_instead_of_archicad(bridge):
    status, body, headers = _raw(bridge.url, "/demo/tv")
    assert status == 200
    page = body.decode("utf-8")
    for needle in ("ТЕСТОВЫЙ СИГНАЛ", "ARCHICAD HUB", "Archicad не подключён", "id=\"clock\""):
        assert needle in page, needle
    assert "script-src" in headers["Content-Security-Policy"]


def test_the_test_card_is_public_so_a_television_needs_no_code(locked_bridge):
    _, base = locked_bridge
    assert _raw(base, "/demo/tv")[0] == 200


def test_the_phone_can_tell_the_television_to_open_the_picture():
    """DLNA: the television is told to open an address, so nobody types it."""
    dlna = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/Dlna.kt"
            ).read_text(encoding="utf-8")
    for needle in ("M-SEARCH * HTTP/1.1", "239.255.255.250:1900", "MediaRenderer:1", "ssdp:all",
                   "SetAVTransportURI", "AVTransport", "friendlyName", "controlURL",
                   "SOAPACTION", "DIDL-Lite", "createMulticastLock", "DLNA.ORG_PN",
                   "errorDescription", "complaints", "fun scan(", "bindSocket",
                   "TRANSPORT_WIFI", "Inet4Address"):
        assert needle in dlna, needle
    app = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/NativeApp.kt"
           ).read_text(encoding="utf-8")
    for needle in ("fun dlnaTvs()", "fun dlnaScan(", "fun dlnaPush(", "fun demoCardUrl()"):
        assert needle in app, needle
    server = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/DemoServer.kt"
              ).read_text(encoding="utf-8")
    assert '"/card.jpg"' in server and "image/jpeg" in server
    assert (ANDROID / "app/src/main/assets/testcard.jpg").exists()
    page = mobile.page()
    for needle in ('id="dlnaScan"', 'id="dlnaPush"', 'id="dlnaTv"', 'id="dlnaHint"', 'id="dlnaNote"',
                   "NativeApp.dlnaScan(", "/stream.mjpg?token=", "video/x-motion-jpeg", "dlnaTarget"):
        assert needle in page, needle


def test_the_stream_can_be_opened_with_a_pairing_token():
    """A television's player has no cookies: it shows a token once instead."""
    bridge = voicebridge.Bridge(port=0, code="Room-Code-42").start()
    try:
        bridge.login("Room-Code-42")
        token = bridge.issue_pair()
        assert bridge.pair_token(token) is True
        assert bridge.pair_token(token) is False  # single use
        assert bridge.pair_token("nonsense") is False
        source = Path(voicebridge.__file__).read_text(encoding="utf-8")
        assert 'path == "/stream.mjpg"' in source and "pair_token(token)" in source
    finally:
        bridge.stop()


def test_the_app_serves_the_test_card_from_the_phone_itself():
    """With no server at all the phone becomes one for the television."""
    demo = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/DemoServer.kt"
            ).read_text(encoding="utf-8")
    for needle in ("ServerSocket", "ТЕСТОВЫЙ СИГНАЛ", "fun start()", "fun stop()",
                   "isSiteLocalAddress", "Content-Length", "AtomicInteger", "fun status()",
                   "addresses", "wlan"):  # Wi-Fi is offered before a VPN address
        assert needle in demo, needle
    app = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/NativeApp.kt"
           ).read_text(encoding="utf-8")
    assert "fun startDemoTv()" in app and "fun stopDemoTv()" in app
    assert "fun demoTvStatus()" in app  # the page learns when the television really asked
    # Whatever was typed at the phone, the card answers - a television is typed at with a remote
    assert "else -> {" in demo and "hits.incrementAndGet()" in demo
    activity = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/ServerActivity.kt"
                ).read_text(encoding="utf-8")
    assert "Демо без сервера" in activity and 'putExtra("demo", true)' in activity


# --------------------------------------------------------------------------- #
# The channel: the bridge on a public address
# --------------------------------------------------------------------------- #
def test_a_page_from_another_origin_cannot_drive_the_bridge(locked_bridge):
    """CSRF and DNS rebinding: the bridge only obeys its own pages."""
    _, base = locked_bridge
    status, body, _ = _raw(base, "/mobile/login", "POST", {"code": "Room-Code-42"},
                           headers={"Origin": "https://evil.example"})
    assert status == 403 and "источника" in json.loads(body)["error"]
    status, _, _ = _raw(base, "/mobile/login", "POST", {"code": "Room-Code-42"},
                        headers={"Origin": base})
    assert status == 200  # its own origin is welcome


def test_a_post_must_speak_json(locked_bridge):
    """A form from another site cannot post here: the content type is part of the door."""
    _, base = locked_bridge
    status, body, _ = _raw(base, "/mobile/login", "POST", b"code=Room-Code-42",
                           headers={"Content-Type": "application/x-www-form-urlencoded"},
                           json_body=False)
    assert status == 415
    status, _, _ = _raw(base, "/mobile/login", "POST", {"code": "Room-Code-42"})
    assert status == 200


def test_an_oversized_body_is_refused(locked_bridge):
    _, base = locked_bridge
    status, body, _ = _raw(base, "/mobile/chat", "POST",
                           b'{"text": "' + b"a" * (2 << 20) + b'"}',
                           headers={"Content-Type": "application/json"}, json_body=False)
    assert status == 413
    assert "большой" in json.loads(body)["error"]


def test_the_session_cookie_is_locked_down(locked_bridge):
    """HttpOnly, Strict, and Secure as soon as the phone came over TLS."""
    _, base = locked_bridge
    _, _, headers = _raw(base, "/mobile/login", "POST", {"code": "Room-Code-42"})
    plain = headers["Set-Cookie"]
    assert "HttpOnly" in plain and "SameSite=Strict" in plain and "Secure" not in plain
    _, _, headers = _raw(base, "/mobile/login", "POST", {"code": "Room-Code-42"},
                         headers={"X-Forwarded-Proto": "https"})
    assert "Secure" in headers["Set-Cookie"]
    token = plain.split(";")[0]
    _, _, headers = _raw(base, "/mobile/logout", "POST", {}, headers={"Cookie": token})
    assert "Max-Age=0" in headers["Set-Cookie"]


def test_the_pages_carry_the_security_headers(bridge):
    status, body, headers = _raw(bridge.url, "/mobile")
    assert status == 200
    csp = headers["Content-Security-Policy"]
    for needle in ("default-src 'self'", "frame-ancestors 'none'", "object-src 'none'",
                   "base-uri 'none'", "form-action 'none'", "connect-src 'self'"):
        assert needle in csp, needle
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert headers["Cache-Control"] == "no-store"
    assert headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert "Python" not in headers["Server"] and "3." not in headers["Server"]


def test_every_page_gets_its_own_nonce(bridge):
    """The inline code is allowed by a nonce, so injected script has nothing to ride on."""
    _, first, headers = _raw(bridge.url, "/mobile")
    _, second, _ = _raw(bridge.url, "/mobile")
    nonce = re.search(r"'nonce-([^']+)'", headers["Content-Security-Policy"]).group(1)
    assert f'<script nonce="{nonce}">' in first.decode("utf-8")
    assert f'<style nonce="{nonce}">' in first.decode("utf-8")
    other = re.search(r"'nonce-([^']+)'", _raw(bridge.url, "/tv")[2]["Content-Security-Policy"])
    assert other.group(1) != nonce


def test_a_new_code_kills_the_old_sessions():
    """A leaked code is revoked without restarting the bridge."""
    bridge = voicebridge.Bridge(port=0, code="First-Code").start()
    try:
        token = bridge.login("First-Code")["token"]
        assert bridge.check(token) is True
        pair = bridge.issue_pair()
        bridge.rotate_code("Second-Code")
        assert bridge.check(token) is False
        assert bridge.login("", pair)["ok"] is False
        assert bridge.login("First-Code")["ok"] is False
        assert bridge.login("Second-Code")["ok"] is True
    finally:
        bridge.stop()


def test_the_code_is_compared_in_constant_time():
    """A guess must not be faster to confirm than to refute."""
    source = Path(voicebridge.__file__).read_text(encoding="utf-8")
    assert "hmac.compare_digest" in source
    assert "secrets.token_urlsafe" in source
    assert "uuid.uuid4().hex" not in source.split("def login")[1].split("def rotate_code")[0]


def test_the_bridge_can_speak_tls(tmp_path):
    """A certificate in front of the bridge: the channel is encrypted end to end."""
    cert, key = tmp_path / "bridge.crt", tmp_path / "bridge.key"
    made = subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
         "-subj", "/CN=127.0.0.1", "-keyout", str(key), "-out", str(cert)],
        capture_output=True, check=False)
    if made.returncode != 0:
        pytest.skip("openssl is not installed")
    bridge = voicebridge.Bridge(port=0, certfile=str(cert), keyfile=str(key)).start()
    try:
        assert bridge.scheme == "https" and bridge.url.startswith("https://")
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        with urllib.request.urlopen(f"{bridge.url}/health", context=context, timeout=10) as answer:
            assert answer.status == 200 and json.loads(answer.read())["bridge"]
        with pytest.raises(OSError):
            # a plain request is refused: the bridge speaks TLS and nothing else
            urllib.request.urlopen(f"http://127.0.0.1:{bridge.port}/health", timeout=10)
    finally:
        bridge.stop()


def test_the_app_survives_a_first_start_without_a_server():
    """The first launch has no address yet: the screen hands over, nothing is half-built."""
    main = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/MainActivity.kt"
            ).read_text(encoding="utf-8")
    # onDestroy() must not touch what onCreate() never made
    assert "::speech.isInitialized" in main
    assert "::tts.isInitialized" in main
    assert "::webView.isInitialized" in main
    # and the bundled page is opened without a query string, which WebView cannot pass to an asset
    assert "android_asset/demo.html?demo=1" not in main
    assert "if (demoActive) return" in main  # a failing page never reloads itself forever
    assert "NativeApp.isDemo" in (Path(__file__).resolve().parents[1]
                                  / "src/archicad_mcp_hub/mobile.py").read_text(encoding="utf-8")


def test_the_app_opens_with_a_splash_that_waits_for_a_touch():
    """Black and gold, the name shimmering, and nothing happens until the screen is touched."""
    import xml.etree.ElementTree as ElementTree

    manifest = ANDROID / "app/src/main/AndroidManifest.xml"
    root = ElementTree.parse(manifest).getroot()
    android = "{http://schemas.android.com/apk/res/android}"
    launchers = [activity.get(android + "name") for activity in root.iter("activity")
                 if any(category.get(android + "name") == "android.intent.category.LAUNCHER"
                        for category in activity.iter("category"))]
    assert launchers == [".SplashActivity"]  # the splash is the front door now

    splash = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/SplashActivity.kt"
              ).read_text(encoding="utf-8")
    for needle in ("ARCHICAD-HUB", "ValueAnimator", "LinearGradient", "BlurMaskFilter",
                   "ACTION_DOWN", "startActivity(Intent(this, MainActivity::class.java))",
                   "finish()", "splash_bg"):
        assert needle in splash, needle
    assert "postDelayed" not in splash and "Timer" not in splash  # no timer: a finger decides
    assert "Typeface.createFromAsset" in splash  # the brand typeface travels with the app

    strings = (ANDROID / "app/src/main/res/values/strings.xml").read_text(encoding="utf-8")
    assert 'Разработано ООО \\"АМП\\"' in strings

    assert (ANDROID / "app/src/main/res/drawable-nodpi/splash_bg.jpg").exists()
    for font in ("play-bold-subset.ttf", "play-regular-subset.ttf"):
        assert (ANDROID / "app/src/main/assets/fonts" / font).exists(), font


def test_the_app_has_its_own_icon():
    """A gold A on black, at every density the launcher may ask for."""
    import xml.etree.ElementTree as ElementTree

    android = "{http://schemas.android.com/apk/res/android}"
    root = ElementTree.parse(ANDROID / "app/src/main/AndroidManifest.xml").getroot()
    application = root.find("application")
    assert application is not None
    assert application.get(android + "icon") == "@mipmap/ic_launcher"
    assert application.get(android + "roundIcon") == "@mipmap/ic_launcher_round"

    res = ANDROID / "app/src/main/res"
    for name in ("mdpi", "hdpi", "xhdpi", "xxhdpi", "xxxhdpi"):
        icon = res / f"mipmap-{name}/ic_launcher.png"
        assert icon.exists(), name
        assert icon.stat().st_size > 200, name  # a picture, not a placeholder
        assert (res / f"mipmap-{name}/ic_launcher_foreground.png").exists(), name

    adaptive = (res / "mipmap-anydpi-v26/ic_launcher.xml").read_text(encoding="utf-8")
    assert "adaptive-icon" in adaptive and "@mipmap/ic_launcher_foreground" in adaptive
    assert "ic_launcher_background" in (res / "values/colors.xml").read_text(encoding="utf-8")


def test_the_answers_can_be_a_womans_or_a_mans_voice():
    """Two voices answer: a woman's and a man's; a click on either plays a sample."""
    page = mobile.page()
    for needle in ('id="voiceSlots"', 'id="voiceSlotNote"', "Женский", "Мужской",
                   "setSlot", "SuperTonic 3", 'id="browserVoices" hidden'):
        assert needle in page, needle
    assert 'id="femaleVoices"' not in page and "setPitch" not in page
    neural = (ANDROID / "app/src/main/java/io/github/privne/archicadhub/NeuralTts.kt"
              ).read_text(encoding="utf-8")
    for needle in ('mapOf("female" to 4, "male" to 9)', "generateWithConfigAndCallback",
                   'mapOf("lang" to "ru")', "AudioTrack.MODE_STREAM", "USAGE_ASSISTANT"):
        assert needle in neural, needle


def test_the_microphone_is_closed_while_the_agent_speaks():
    """A phone that hears its own answer takes it for the next question."""
    page = mobile.page()
    for needle in ("function muteMicrophone()", "function unmuteMicrophone()",
                   "window.onNativeTtsState = onNativeTtsState", "if (speaking) return;",
                   "speak(message.text, () => startMicrophone(message.id))",
                   "micWanted = micWanted || listening;", "speechWatchdog",
                   '"Говорю…"', "}, true);"):
        assert needle in page, needle
    kotlin = ANDROID / "app/src/main/java/io/github/privne/archicadhub"
    neural = (kotlin / "NeuralTts.kt").read_text(encoding="utf-8")
    assert "onState?.invoke(true)" in neural and "onState?.invoke(false)" in neural
    tts = (kotlin / "Tts.kt").read_text(encoding="utf-8")
    assert "UtteranceProgressListener" in tts and "onState?.invoke(false)" in tts
    main = (kotlin / "MainActivity.kt").read_text(encoding="utf-8")
    assert "window.onNativeTtsState && window.onNativeTtsState($speaking)" in main


def test_the_answering_voice_is_a_bundled_neural_model():
    """The voice is a model fetched by a script with checked sums, never a file in the repo."""
    root = Path(__file__).resolve().parents[1]
    script = (root / "mobile/fetch-tts.sh").read_text(encoding="utf-8")
    for needle in ('VERSION="2.0.4"', "releases/download/v$VERSION/sherpa-onnx-$VERSION.aar",
                   'MODEL_NAME="sherpa-onnx-supertonic-3-tts-int8-2026-05-11"',
                   "releases/download/tts-models/$MODEL_NAME.tar.bz2", "sha256sum -c",
                   "jni/arm64-v8a", "voice.bin"):
        assert needle in script, needle
    ignore = (root / ".gitignore").read_text(encoding="utf-8")
    assert "mobile/android/libs/" in ignore and "assets/tts/" in ignore
    build = (root / "mobile/build.sh").read_text(encoding="utf-8")
    for needle in ("sherpa-onnx.jar", "-0 onnx", "lib/{path.parent.name}/{path.name}"):
        assert needle in build, needle
    assert "implementation(files(\"../../libs/sherpa-onnx.jar\"))" in (
        root / "mobile/android/app/build.gradle.kts").read_text(encoding="utf-8")
