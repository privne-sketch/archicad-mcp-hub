"""Voice: speech in, speech out, and a spoken question with a spoken answer.

The heavy lifting happens in the browser (see :mod:`archicad_mcp_hub.voicebridge`); this
module is the small client the tools and the ``archicad-hub voice`` command use. It keeps
one bridge per machine on ``127.0.0.1:8766`` (``ARCHICAD_MCP_VOICE_PORT``), starts it on
demand and talks to it over HTTP, so the CLI and the MCP server can share one bridge.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from typing import Any

from .voicebridge import DEFAULT_LANG, Bridge, VoiceError

DEFAULT_PORT = 8766
DEFAULT_LISTEN_SECONDS = 30.0
DEFAULT_ASK_SECONDS = 60.0

_bridge: Bridge | None = None
_active_url: str | None = None
_lock = threading.Lock()


def enabled() -> bool:
    """Voice is on unless ``ARCHICAD_MCP_VOICE=0``."""
    return os.environ.get("ARCHICAD_MCP_VOICE", "1").strip().lower() not in ("0", "false", "no", "off")


def lang() -> str:
    """Speech language, as a BCP-47 tag the browser understands."""
    return os.environ.get("ARCHICAD_MCP_VOICE_LANG", DEFAULT_LANG).strip() or DEFAULT_LANG


def port() -> int:
    try:
        return int(os.environ.get("ARCHICAD_MCP_VOICE_PORT", str(DEFAULT_PORT)))
    except ValueError:
        return DEFAULT_PORT


def host() -> str:
    """Interface the bridge listens on: localhost only, unless the TV must reach it."""
    configured = os.environ.get("ARCHICAD_MCP_VOICE_HOST", "").strip()
    return configured or "127.0.0.1"


def base_url() -> str:
    return f"http://127.0.0.1:{port()}"


def _probe(url: str) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(f"{url}/health", timeout=0.5) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def ensure_bridge() -> str:
    """Return the base URL of a running bridge, starting one if nothing answers."""
    global _active_url, _bridge
    existing = _probe(base_url())
    if existing and existing.get("running"):
        _active_url = base_url()
        return _active_url
    with _lock:
        if _bridge is None or not _bridge.running:
            _bridge = Bridge(host=host(), port=port(), lang=lang(),
                             certfile=os.environ.get("ARCHICAD_MCP_BRIDGE_CERT", ""),
                             keyfile=os.environ.get("ARCHICAD_MCP_BRIDGE_KEY", "")).start()
        _active_url = _bridge.url
    return _active_url


def stop_bridge() -> None:
    """Stop the bridge started by this process (tests and CLI shutdown)."""
    global _active_url, _bridge
    with _lock:
        bridge, _bridge = _bridge, None
        _active_url = None
    if bridge is not None:
        bridge.stop()


def _post(path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    url = f"{_active_url or base_url()}{path}"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            message = json.loads(body).get("error", body)
        except (json.JSONDecodeError, AttributeError):
            message = body
        raise VoiceError(message or exc.reason) from exc
    except urllib.error.URLError as exc:
        raise VoiceError(
            f"The voice bridge is not answering at {_active_url or base_url()}. "
            "Run `archicad-hub voice`."
        ) from exc


def status() -> dict[str, Any]:
    """Microphone, speech engines and the bridge, without starting anything."""
    on = enabled()
    state = _probe(_active_url or base_url()) or {
        "running": False,
        "bridge": None,
        "clients": 0,
        "pending": 0,
        "lang": lang(),
    }
    state["enabled"] = on
    state["hint"] = None
    if on and not state.get("clients"):
        state["hint"] = ("Run `archicad-hub voice`, open the printed URL in Chrome or Edge "
                         "and allow the microphone.")
    return state


def listen(timeout_s: float = DEFAULT_LISTEN_SECONDS) -> dict[str, Any]:
    """Record the user's microphone and return the transcript."""
    if not enabled():
        raise VoiceError("Voice is off (ARCHICAD_MCP_VOICE=0).")
    ensure_bridge()
    return _post("/listen", {"timeout_s": float(timeout_s)}, timeout_s + 5)


def speak(text: str) -> dict[str, Any]:
    """Say ``text`` through the browser's speech synthesis."""
    if not enabled():
        raise VoiceError("Voice is off (ARCHICAD_MCP_VOICE=0).")
    if not (text or "").strip():
        raise VoiceError("text is empty.")
    ensure_bridge()
    return _post("/say", {"text": text}, 10)


def ask(question: str, timeout_s: float = DEFAULT_ASK_SECONDS) -> dict[str, Any]:
    """Speak ``question`` and wait for the user's spoken answer."""
    if not enabled():
        raise VoiceError("Voice is off (ARCHICAD_MCP_VOICE=0).")
    if not (question or "").strip():
        raise VoiceError("question is empty.")
    ensure_bridge()
    return _post("/ask", {"question": question, "timeout_s": float(timeout_s)}, timeout_s + 5)


# --------------------------------------------------------------------------- #
# Desktop helpers: clipboard and typing, both optional
# --------------------------------------------------------------------------- #
def devices() -> list[dict[str, Any]]:
    """Microphones the browser page reports, with the level it measured for each."""
    url = f"{_active_url or base_url()}/devices"
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception:
        return []
    return list(data.get("devices") or []) if isinstance(data, dict) else []


def continuous(on: bool, device_id: str = "") -> dict[str, Any]:
    """Switch hands-free listening in every open page: each phrase becomes a task."""
    return _post("/tv/continuous", {"on": bool(on), "deviceId": device_id}, 10)


def copy_text(text: str) -> bool:
    """Put ``text`` on the clipboard. Returns False when no clipboard tool exists."""
    commands: list[list[str]] = []
    if shutil.which("pbcopy"):
        commands.append(["pbcopy"])
    if shutil.which("clip"):
        commands.append(["clip"])
    if shutil.which("wl-copy"):
        commands.append(["wl-copy"])
    if shutil.which("xclip"):
        commands.append(["xclip", "-selection", "clipboard"])
    if not commands:
        return False
    for command in commands:
        try:
            subprocess.run(command, input=text.encode("utf-8"), check=False,
                           capture_output=True, timeout=5)
            return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def active_window_title() -> str | None:
    """Title of the focused window, to give the focus back after the browser took it."""
    try:
        import pyautogui

        return getattr(pyautogui.getActiveWindow(), "title", "") or None
    except Exception:
        return None


def type_text(text: str, window_title: str | None = None) -> bool:
    """Type ``text`` into ``window_title`` (or the focused window) and press Enter.

    Russian text cannot be typed key by key with PyAutoGUI, so the text goes through the
    clipboard and is pasted. Requires ``archicad-mcp-hub[desktop]``.
    """
    try:
        import pyautogui
    except ImportError:
        return False
    if window_title:
        try:
            for window in pyautogui.getAllWindows():
                if window_title in (getattr(window, "title", "") or ""):
                    window.activate()
                    time.sleep(0.3)
                    break
        except Exception:
            pass
    if not copy_text(text):
        return False
    pyautogui.hotkey("command" if sys.platform == "darwin" else "ctrl", "v")
    pyautogui.press("enter")
    return True


# --------------------------------------------------------------------------- #
# Console: `archicad-hub voice`
# --------------------------------------------------------------------------- #
def run_console(copy: bool = True, type_into_window: bool = False,
                open_browser: bool = True, poll: float = 1.0) -> int:
    """Run the bridge, open the page and print everything the user says."""
    url = ensure_bridge()
    previous = active_window_title() if type_into_window else None
    print(f"Голосовой мост: {url}")
    print("Откройте ссылку в Chrome или Edge, разрешите микрофон и говорите в кнопку.")
    if copy:
        print("Каждая фраза копируется в буфер обмена — вставьте её в чат (Ctrl+V).")
    if type_into_window:
        print("Каждая фраза вставляется в активное окно и отправляется Enter.")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:  # pragma: no cover - no browser in a headless session
            pass
    try:
        while True:
            text = _next_transcript(url, poll)
            if not text:
                continue
            print(f"Вы: {text}")
            if copy:
                copy_text(text)
            if type_into_window:
                type_text(text, previous)
    except KeyboardInterrupt:
        print("\nГолосовой мост остановлен.")
    return 0


def next_transcript(timeout_s: float = 1.0) -> str | None:
    """Wait for the next phrase the page recognised and return it, or None."""
    return _next_transcript(_active_url or ensure_bridge(), float(timeout_s))


def _next_transcript(url: str, timeout: float) -> str | None:
    bridge = _bridge
    if bridge is not None and bridge.running:
        return bridge.next_transcript(timeout)
    try:
        with urllib.request.urlopen(f"{url}/next?timeout={timeout}", timeout=timeout + 5) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception:
        return None
    return data.get("text") if isinstance(data, dict) else None
