"""Voice bridge: speech in, speech out, and a spoken question with a spoken answer.

The tests drive the HTTP bridge exactly the way the browser page does: an SSE connection
stands in for the page, ``POST /result`` for the microphone. No browser and no microphone
are needed, so the whole protocol is covered on a headless machine.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from archicad_mcp_hub import server, voice, voicebridge


def _post(url: str, path: str, payload: dict) -> dict:
    request = urllib.request.Request(
        f"{url}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return json.loads(exc.read().decode("utf-8"))


def _event(response) -> dict:
    """Read the next SSE data line, skipping the greeting, pings and blank separators."""
    for _ in range(10):
        line = response.readline().decode("utf-8")
        if line.startswith("data: "):
            return json.loads(line[len("data: "):])
        if line.startswith(":") or not line.strip():
            continue
        raise AssertionError(f"unexpected SSE line: {line!r}")
    raise AssertionError("no SSE event arrived")


@pytest.fixture(autouse=True)
def clean_voice(monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_VOICE", "1")
    monkeypatch.setenv("ARCHICAD_MCP_VOICE_PORT", "0")
    yield
    voice.stop_bridge()


@pytest.fixture
def bridge():
    bridge = voicebridge.Bridge(port=0).start()
    yield bridge
    bridge.stop()


@pytest.fixture
def page(bridge):
    """An open browser page is just an SSE client; keep it open for the whole test."""
    response = urllib.request.urlopen(f"{bridge.url}/events", timeout=5)
    assert response.readline() == b": connected\n"
    assert bridge.clients() == 1
    yield response
    response.close()


def _background(fn, *args, **kwargs):
    box: dict = {}

    def run():
        box["result"] = fn(*args, **kwargs)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    time.sleep(0.15)
    return thread, box


# --------------------------------------------------------------------------- #
# The bridge itself
# --------------------------------------------------------------------------- #
def test_page_and_health(bridge):
    with urllib.request.urlopen(f"{bridge.url}/", timeout=5) as response:
        html = response.read().decode("utf-8")
    assert "SpeechRecognition" in html
    assert "speechSynthesis" in html
    assert "Нажмите и говорите" in html

    health = json.loads(urllib.request.urlopen(f"{bridge.url}/health", timeout=5).read())
    assert health["running"] is True
    assert health["clients"] == 0
    assert health["bridge"] == bridge.url


def test_listen_without_a_page_explains_what_to_do(bridge):
    with pytest.raises(voicebridge.VoiceError) as caught:
        bridge.listen(0.2)
    assert bridge.url in str(caught.value)
    assert "Chrome" in str(caught.value)


def test_speak_without_a_page_explains_what_to_do(bridge):
    with pytest.raises(voicebridge.VoiceError) as caught:
        bridge.speak("Привет")
    assert bridge.url in str(caught.value)


def test_speak_reaches_the_page(bridge, page):
    result = bridge.speak("Строю стену")
    assert result["ok"] is True and result["clients"] == 1
    assert _event(page) == {"type": "speak", "text": "Строю стену"}


def test_listen_returns_the_page_answer(bridge, page):
    thread, box = _background(bridge.listen, 3, request_id="r1")
    assert _post(bridge.url, "/result", {"id": "r1", "text": "  Создай стену  "})["ok"] is True
    thread.join(3)
    assert box["result"] == {"ok": True, "id": "r1", "text": "Создай стену", "timedOut": False}
    assert _event(page)["type"] == "listen"


def test_listen_times_out_when_nobody_speaks(bridge, page):
    result = bridge.listen(0.2, request_id="r2")
    assert result["timedOut"] is True
    assert result["text"] == ""


def test_ask_speaks_the_question_and_waits_for_the_answer(bridge, page):
    thread, box = _background(bridge.ask, "Какой этаж?", 3, request_id="q1")
    event = _event(page)
    assert event == {"type": "ask", "id": "q1", "text": "Какой этаж?", "lang": bridge.lang}
    _post(bridge.url, "/result", {"id": "q1", "text": "Второй"})
    thread.join(3)
    assert box["result"]["answer"] == "Второй"
    assert box["result"]["timedOut"] is False


def test_ask_times_out(bridge, page):
    result = bridge.ask("Вопрос?", 0.2, request_id="q3")
    assert result["timedOut"] is True and result["answer"] == ""


def test_unknown_result_id_is_reported(bridge, page):
    assert _post(bridge.url, "/result", {"id": "nope", "text": "x"})["ok"] is False


def test_dictation_queue(bridge):
    bridge.push_transcript("  Первая фраза  ")
    bridge.push_transcript("   ")
    assert bridge.next_transcript(0.1) == "Первая фраза"
    assert bridge.next_transcript(0.05) is None


def test_http_listen_is_what_the_client_uses(bridge, page):
    thread, box = _background(_post, bridge.url, "/listen", {"id": "h1", "timeout_s": 3})
    _post(bridge.url, "/result", {"id": "h1", "text": "По HTTP"})
    thread.join(3)
    assert box["result"]["text"] == "По HTTP"


# --------------------------------------------------------------------------- #
# The client the tools use
# --------------------------------------------------------------------------- #
def test_voice_ask_round_trip(bridge, page, monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_VOICE_PORT", str(bridge.port))
    thread, box = _background(voice.ask, "Продолжаем?", 3)
    event = _event(page)
    assert event["type"] == "ask"
    _post(bridge.url, "/result", {"id": event["id"], "text": "Да"})
    thread.join(3)
    assert box["result"]["answer"] == "Да"
    assert box["result"]["timedOut"] is False


def test_voice_status_reports_a_running_bridge(bridge, page, monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_VOICE_PORT", str(bridge.port))
    state = voice.status()
    assert state["running"] is True
    assert state["clients"] == 1
    assert state["enabled"] is True


def test_voice_status_without_a_bridge_gives_a_hint(monkeypatch):
    state = voice.status()
    assert state["running"] is False
    assert "archicad-hub voice" in state["hint"]


def test_voice_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_VOICE", "0")
    with pytest.raises(voice.VoiceError):
        voice.speak("Привет")
    assert voice.status()["enabled"] is False


def test_voice_speak_starts_a_bridge_on_a_free_port(monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_VOICE_PORT", "0")
    with pytest.raises(voice.VoiceError) as caught:
        voice.speak("Привет")
    assert "Chrome" in str(caught.value)
    assert voice.status()["running"] is True


# --------------------------------------------------------------------------- #
# MCP tools
# --------------------------------------------------------------------------- #
def test_voice_tools_are_registered():
    names = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
    assert {"archicad_voice_status", "archicad_voice_listen",
            "archicad_voice_say", "archicad_voice_ask"} <= names


def test_voice_status_tool_needs_no_archicad():
    result = asyncio.run(server.mcp.call_tool("archicad_voice_status", {}))
    data = getattr(result, "structured_content", None) or json.loads(result.content[0].text)
    assert data["enabled"] is True
    assert "hint" in data


class _Text:
    def __init__(self, text):
        self.text = text


class _Error:
    """Shape of an MCP error result, so tests read both SDK versions the same way."""

    is_error = True
    structured_content = None

    def __init__(self, text):
        self.content = [_Text(text)]


def _call(name, arguments):
    try:
        return asyncio.run(server.mcp.call_tool(name, arguments))
    except Exception as exc:  # mcp 2.x raises ToolError instead of returning a result
        return _Error(str(exc))


def test_voice_say_tool_refuses_without_a_page():
    result = _call("archicad_voice_say", {"text": "Привет"})
    text = result.content[0].text
    assert "Chrome" in text or "page" in text


def test_voice_say_tool_rejects_empty_text():
    result = _call("archicad_voice_say", {"text": "   "})
    assert "empty" in result.content[0].text


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
def test_cli_status(monkeypatch, capsys):
    from archicad_mcp_hub.__main__ import main

    assert main(["voice", "status"]) == 0
    assert '"enabled"' in capsys.readouterr().out


def test_cli_say_without_a_page(monkeypatch, capsys):
    from archicad_mcp_hub.__main__ import main

    assert main(["voice", "say", "Привет"]) == 1
    assert "Chrome" in capsys.readouterr().out


def test_cli_ask_needs_a_question(monkeypatch, capsys):
    from archicad_mcp_hub.__main__ import main

    assert main(["voice", "ask"]) == 2
    assert "Usage" in capsys.readouterr().out
