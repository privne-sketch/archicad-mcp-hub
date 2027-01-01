"""TV: Archicad on the room's TV, driven from the couch.

Why this module
---------------
A design review is a room event: the model is discussed on the biggest screen, and the person
holding the remote is not at the keyboard. Two things have to work for that.

**Getting the picture on the TV.** Two ways, both supported, because they fail differently:

1. *Wireless display (Miracast)* — Windows duplicates or extends the desktop onto the TV, so
   Archicad and the ChatGPT window appear on it as they are. Pairing is a one-time OS action:
   :func:`open_connect_panel` opens «Connect to a wireless display» (on the Xiaomi TV the same
   mode is called Screen Cast / Miracast), then :func:`display_switch` picks «duplicate» or
   «extend» with Windows' own ``DisplaySwitch.exe``. Nothing is installed and no third-party
   protocol is spoken.
2. *Browser stream* — the bridge serves an MJPEG stream of the Archicad window at
   ``http://<pc-ip>:<port>/tv``. Any TV with a browser can open it, including a Xiaomi TV where
   Miracast is blocked by the network (guest Wi-Fi, client isolation, corporate SSIDs). The page
   is written for a couch: large type, safe areas for TV overscan, remote-key navigation.

**Voice from the remote.** The microphone in the TV remote belongs to the TV's own assistant, not
to a browser page, so it cannot be read directly. The page therefore uses the browser's speech
recognition when the TV browser has one, and otherwise the remote's «OK» key starts listening on
the computer's microphone (the same push-to-talk the voice bridge already does). Either way the
words reach the agent as text and go through the router like a typed request.

What the remote does
--------------------
:func:`remote_action` maps TV remote keys to actions. View navigation (next/previous sheet, 3D
on/off) is executed directly — pressing the remote *is* the user's confirmation, and only these
whitelisted view commands are allowed through. Everything else, starting with any change to the
project, stays with the agent: the transcript becomes a plan and the agent asks before writing.
"""

from __future__ import annotations

import os
import queue
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from typing import Any

TV_MAC_ENV = "ARCHICAD_MCP_TV_MAC"
TV_STREAM_FPS = 2.0
TV_STREAM_QUALITY = 70
TV_STREAM_WIDTH = 1280

# Windows' own display switcher: no protocol, no dependencies, present since Windows 7.
DISPLAY_MODES = {
    "internal": "/internal",   # PC screen only
    "clone": "/clone",         # duplicate
    "duplicate": "/clone",
    "extend": "/extend",       # extend
    "external": "/external",   # second screen only
}
CONNECT_PANEL = "ms-settings:connectabledevices:devicediscovery"

# The remote's keys, as a TV browser reports them. Only view navigation is executed directly:
# a keypress is the user's confirmation, and it must never be able to change the project.
KEY_ACTIONS: dict[str, tuple[str, str, bool]] = {
    "ArrowLeft": ("previous", "Предыдущий лист", True),
    "ArrowRight": ("next", "Следующий лист", True),
    "ArrowUp": ("zoom_in", "Приблизить", False),
    "ArrowDown": ("zoom_out", "Отдалить", False),
    "Enter": ("voice", "Голосовая команда", False),
    " ": ("voice", "Голосовая команда", False),
    "Back": ("back", "Назад", False),
    "GoBack": ("back", "Назад", False),
    "BrowserBack": ("back", "Назад", False),
    "Escape": ("back", "Назад", False),
    "Home": ("home", "Что открыто и что можно сказать", False),
    "MediaPlayPause": ("toggle_3d", "Показать или скрыть 3D", True),
    "MediaTrackNext": ("next", "Следующий лист", True),
    "MediaTrackPrevious": ("previous", "Предыдущий лист", True),
}
MENU_ACTIONS = {"next": 20743, "previous": 20741, "toggle_3d": 1805}


class TVError(RuntimeError):
    """The TV picture or the remote channel could not be set up."""


# --------------------------------------------------------------------------- #
# Network: where the TV is and how to reach this computer
# --------------------------------------------------------------------------- #
def lan_addresses() -> list[str]:
    """IPv4 addresses this computer answers on, the one that reaches the Internet first."""
    found: list[str] = []
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        found.append(probe.getsockname()[0])
    except OSError:
        pass
    finally:
        probe.close()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = info[4][0]
            if address not in found and not address.startswith("127."):
                found.append(address)
    except OSError:
        pass
    return found


def _normalise_mac(text: str) -> str:
    return (text or "").replace("-", ":").replace(".", ":").strip().upper()


def arp_entries(text: str) -> list[dict[str, str]]:
    """Parse ``arp -a`` output (Windows and Linux formats) into ``[{ip, mac}]``."""
    entries: list[dict[str, str]] = []
    for line in (text or "").splitlines():
        candidate = line.strip()
        if not candidate or candidate.lower().startswith(("interface:", "interfaces:")):
            continue
        ip = mac = ""
        if candidate.startswith("?"):  # Linux: ? (192.168.1.10) at 58:5e:2f:c8:e2:90 [ether]
            start, end = candidate.find("("), candidate.find(")")
            ip = candidate[start + 1:end] if start >= 0 and end > start else ""
            parts = candidate.split()
            mac = next((part for part in parts if _normalise_mac(part).count(":") == 5), "")
        else:  # Windows:   192.168.1.10     58-5e-2f-c8-e2-90    dynamic
            parts = candidate.split()
            if len(parts) >= 2 and parts[0].count(".") == 3:
                ip, mac = parts[0], parts[1]
        address = _normalise_mac(mac)
        if ip.count(".") == 3 and address.count(":") == 5:
            entries.append({"ip": ip, "mac": address})
    return entries


def find_tv(arp_text: str, mac: str = "") -> dict[str, Any]:
    """The TV's address in ``arp -a`` output.

    ``mac`` may be a full address or just the vendor prefix (three octets), so the sticker on the
    back of the TV is enough: ``ARCHICAD_MCP_TV_MAC=58:5E:2F``. Without a MAC every neighbour is
    returned as a candidate, because the TV is not marked in the table.
    """
    wanted = _normalise_mac(mac)
    entries = arp_entries(arp_text)
    if not wanted:
        return {"tv": None, "candidates": entries, "note": "Задайте ARCHICAD_MCP_TV_MAC, чтобы "
                "выбрать телевизор из списка соседей."}
    prefix = wanted[:8] if wanted.count(":") < 5 else wanted
    for entry in entries:
        if entry["mac"].startswith(prefix):
            return {"tv": entry, "candidates": entries, "note": None}
    return {"tv": None, "candidates": entries,
            "note": f"MAC {prefix} не найден в arp-таблице: включите телевизор и проверьте, что "
                    "он в той же Wi-Fi сети."}


def bridge_url(host: str, port: int, page: str = "/tv", scheme: str = "http") -> str:
    """Any page of the bridge: ``/tv`` for the television, ``/mobile`` for the phone.

    ``scheme`` is ``https`` when a certificate sits in front of the bridge, which is the sane way
    to publish it on the internet.
    """
    return f"{scheme}://{host}:{int(port)}{page}"


def tv_url(host: str, port: int, scheme: str = "http") -> str:
    """The page to open in the TV's browser."""
    return bridge_url(host, port, "/tv", scheme)


def mobile_url(host: str, port: int, scheme: str = "http") -> str:
    """The page to open on the phone: the same bridge, its microphone and its screen."""
    return bridge_url(host, port, "/mobile", scheme)


# --------------------------------------------------------------------------- #
# Windows: wireless display and the display mode
# --------------------------------------------------------------------------- #
def _run(command: list[str], timeout: float = 15.0) -> tuple[bool, str]:
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                                check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    output = (result.stdout or "").strip() or (result.stderr or "").strip()
    return result.returncode == 0, output


def display_switch(mode: str = "duplicate") -> dict[str, Any]:
    """Switch the Windows display mode: internal, duplicate, extend or external."""
    key = (mode or "").strip().lower()
    if key not in DISPLAY_MODES:
        raise TVError(f"Unknown display mode '{mode}'. Choose from: "
                      + ", ".join(sorted(set(DISPLAY_MODES))) + ".")
    if os.name != "nt":
        return {"ok": False, "mode": key, "command": None,
                "note": "DisplaySwitch.exe есть только в Windows; на другой системе переключите "
                        "режим экрана средствами системы."}
    argument = DISPLAY_MODES[key]
    ok, output = _run(["DisplaySwitch.exe", argument])
    return {"ok": ok, "mode": key, "command": f"DisplaySwitch.exe {argument}", "output": output,
            "note": None if ok else "DisplaySwitch.exe не запустился: переключите режим экрана "
                                     "клавишами Win+P."}


def open_connect_panel() -> dict[str, Any]:
    """Open «Connect to a wireless display» so the TV can be paired (one-time action)."""
    if os.name != "nt":
        return {"ok": False, "command": None,
                "note": "Панель подключения беспроводного дисплея есть только в Windows."}
    ok, output = _run(["explorer.exe", CONNECT_PANEL])
    return {"ok": ok, "command": f"explorer.exe {CONNECT_PANEL}", "output": output,
            "note": "На телевизоре выберите источник сигнала «Screen Cast / Miracast» и включите "
                    "приём, затем выберите телевизор в открывшейся панели."}


# --------------------------------------------------------------------------- #
# The remote
# --------------------------------------------------------------------------- #
def remote_action(key: str) -> dict[str, Any]:
    """What a remote key means: the action, its label and whether it touches the project."""
    action = KEY_ACTIONS.get(str(key))
    if action is None:
        return {"key": key, "action": "unknown", "label": "Не назначено", "executes": False,
                "note": "Клавиша не назначена: используйте стрелки, OK, Back или Home."}
    name, label, executes = action
    return {"key": key, "action": name, "label": label, "executes": executes,
            "menuAction": MENU_ACTIONS.get(name)}


def remote_keys() -> list[dict[str, Any]]:
    """Every key the page understands, for the status answer and the docs."""
    seen: dict[str, dict[str, Any]] = {}
    for key in KEY_ACTIONS:
        entry = remote_action(key)
        seen.setdefault(entry["action"], entry)
    return list(seen.values())


# --------------------------------------------------------------------------- #
# The picture: MJPEG of the Archicad window
# --------------------------------------------------------------------------- #
class TVStream:
    """A thread that captures the screen and hands JPEG frames to the bridge.

    ``capture`` returns ``(png_bytes, width, height)``; by default it is the desktop screenshot
    of the whole screen, so both Archicad and the ChatGPT window are on the TV. The frames are
    produced only while someone is watching: ``frame()`` blocks, so the loop stops when the last
    page disconnects and ``stop()`` is called.
    """

    def __init__(self, fps: float = TV_STREAM_FPS, quality: int = TV_STREAM_QUALITY,
                 width: int = TV_STREAM_WIDTH,
                 capture: Callable[[], tuple[bytes, int, int]] | None = None) -> None:
        self.fps = max(0.2, min(float(fps), 15.0))
        self.quality = max(20, min(int(quality), 95))
        self.width = max(320, int(width))
        self.capture = capture or self._capture_screen
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._frames: queue.Queue = queue.Queue(maxsize=2)
        self._lock = threading.Lock()
        self.clients = 0
        self.frames = 0
        self.last_error: str | None = None
        self.started_at: float | None = None

    # ------------------------------------------------------------------ capture
    @staticmethod
    def _capture_screen() -> tuple[bytes, int, int]:
        from . import desktop as desktop_module

        payload, description = desktop_module.screenshot_payload(max_edge=1920)
        size = description if isinstance(description, dict) else {}
        return payload, int(size.get("width") or 1920), int(size.get("height") or 1080)

    def _frame_bytes(self) -> bytes | None:
        try:
            png, width, height = self.capture()
        except Exception as exc:  # the screen may be locked, the session may be gone
            self.last_error = str(exc)
            return None
        try:
            from PIL import Image
        except ImportError as exc:
            raise TVError("Для потока на телевизор нужен Pillow: pip install "
                          "\"archicad-mcp-hub[desktop]\".") from exc
        import io

        with Image.open(io.BytesIO(png)) as image:
            if image.width > self.width:
                ratio = self.width / image.width
                image = image.resize((self.width, max(1, int(image.height * ratio))))
            buffer = io.BytesIO()
            image.convert("RGB").save(buffer, "JPEG", quality=self.quality)
        return buffer.getvalue()

    def _loop(self) -> None:
        while not self._stop.is_set():
            started = time.time()
            frame = self._frame_bytes()
            if frame:
                self.frames += 1
                try:
                    self._frames.put_nowait((frame, time.time()))
                except queue.Full:
                    try:
                        self._frames.get_nowait()
                        self._frames.put_nowait((frame, time.time()))
                    except queue.Empty:
                        pass
            time.sleep(max(0.0, 1.0 / self.fps - (time.time() - started)))

    # ----------------------------------------------------------------- lifecycle
    def start(self) -> TVStream:
        with self._lock:
            if self._thread is not None:
                return self
            self._stop.clear()
            self.started_at = time.time()
            self._thread = threading.Thread(target=self._loop, name="archicad-tv-stream",
                                            daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        with self._lock:
            thread, self._thread = self._thread, None
        self._stop.set()
        if thread is not None:
            thread.join(timeout=3)

    @property
    def running(self) -> bool:
        return self._thread is not None

    def frame(self, timeout: float = 5.0) -> tuple[bytes, float] | None:
        """The newest frame, or None when the capture produced nothing in time."""
        try:
            return self._frames.get(timeout=timeout)
        except queue.Empty:
            return None

    def status(self) -> dict[str, Any]:
        return {"running": self.running, "fps": self.fps, "quality": self.quality,
                "width": self.width, "frames": self.frames, "clients": self.clients,
                "error": self.last_error}


# --------------------------------------------------------------------------- #
# The page the TV opens
# --------------------------------------------------------------------------- #
def test_card() -> str:
    """The picture a television shows while there is no Archicad to stream.

    Demo mode has no server behind it, so the bridge (or the phone itself) answers with this
    page: black and gold, the word «тестовый сигнал» and a clock that proves the page is live.
    """
    return """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Archicad Hub · тест</title>
<style>
  body { margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
         background: radial-gradient(80% 60% at 50% 30%, #1a1710, #05060a 70%);
         color: #e9e6df; font: 34px/1.4 "Segoe UI", Roboto, Arial, sans-serif; }
  main { text-align: center; padding: 6vh 5vw; }
  h1 { margin: 0; font-size: 64px; letter-spacing: .18em; color: #d4af37; font-weight: 700; }
  h2 { margin: 24px 0 0; font-size: 40px; letter-spacing: .22em; color: #f0d78c; }
  p { color: #8b8f98; font-size: 30px; margin: 28px 0 0; }
  #clock { color: #e9e6df; font-variant-numeric: tabular-nums; }
</style></head>
<body><main>
  <h1>ARCHICAD HUB</h1>
  <h2>ТЕСТОВЫЙ СИГНАЛ</h2>
  <p>Телевизор в сети и видит мост.<br>Демо-режим: Archicad не подключён.</p>
  <p id="clock">—</p>
</main>
<script>
function tick() {
  document.getElementById('clock').textContent = new Date().toLocaleString('ru-RU');
}
tick(); setInterval(tick, 1000);
</script>
</body></html>"""


def tv_page(url: str = "") -> str:
    """HTML for the TV: the stream, the remote keys, and voice when the browser has it."""
    return """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Archicad на телевизоре</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body { margin: 0; background: #0b0f14; color: #eef3f8;
         font: 28px/1.4 -apple-system, "Segoe UI", Roboto, sans-serif; }
  /* TV overscan: keep everything away from the edges of the panel. */
  main { padding: 4vh 5vw; display: grid; grid-template-rows: auto 1fr auto; gap: 2vh;
         min-height: 100vh; }
  header { display: flex; justify-content: space-between; align-items: baseline; gap: 2vw; }
  h1 { font-size: 34px; font-weight: 600; margin: 0; }
  #state { font-size: 24px; color: #9fb3c8; text-align: right; }
  body.live #state { color: #6ee7a8; }
  #screen { width: 100%; background: #000; border-radius: 12px; min-height: 40vh;
            display: flex; align-items: center; justify-content: center; overflow: hidden; }
  #screen img { width: 100%; height: auto; display: block; }
  #screen .hint { color: #6f8296; font-size: 26px; padding: 4vh 4vw; text-align: center; }
  footer { display: grid; grid-template-columns: repeat(4, 1fr); gap: 1.5vw; }
  .key { background: #141b23; border: 1px solid #263340; border-radius: 10px;
         padding: 14px 18px; font-size: 24px; }
  .key b { display: block; font-size: 26px; margin-bottom: 4px; }
  #heard { font-size: 30px; color: #cfe0ef; min-height: 42px; }
  body.listening #screen { outline: 6px solid #e05d5d; }
</style>
</head>
<body>
<main>
  <header>
    <h1>Archicad · рабочее место</h1>
    <div><div id="state">подключение…</div><div id="mic" style="font-size:22px;color:#6f8296">
      микрофон компьютера</div></div>
  </header>
  <section id="screen">
    <img id="stream" alt="Рабочее место Archicad" hidden>
    <div class="hint" id="hint">Поток остановлен. Попросите агента: «выведи Archicad на телевизор».</div>
  </section>
  <footer>
    <div class="key"><b>◀ ▶</b>лист назад / вперёд</div>
    <div class="key"><b>OK</b>голосовая команда</div>
    <div class="key"><b>▲ ▼</b>приблизить / отдалить</div>
    <div class="key"><b>Back</b>назад</div>
  </footer>
</main>
<script>
const state = document.getElementById('state');
const stream = document.getElementById('stream');
const hint = document.getElementById('hint');
let listening = false;

/* A television has no keyboard: the phone hands it a one-time link with a pairing token. */
const pairToken = new URLSearchParams(location.search).get('code');
if (pairToken) {
  state.textContent = 'вход по ссылке…';
  fetch('/mobile/login', {method: 'POST', headers: {'Content-Type': 'application/json'},
                          body: JSON.stringify({token: pairToken})})
    .then((response) => response.json())
    .then((data) => {
      if (data.ok) { history.replaceState(null, '', '/tv'); location.reload(); }
      else { state.textContent = 'ссылка не подошла: запросите новую в настройках телефона'; }
    })
    .catch(() => { state.textContent = 'мост не отвечает'; });
}

function setState(text, live) {
  state.textContent = text;
  document.body.classList.toggle('live', !!live);
}

async function startStream() {
  stream.src = '/stream.mjpg?' + Date.now();
  stream.hidden = false;
  hint.hidden = true;
  setState('поток идёт', true);
  stream.onerror = () => { stream.hidden = true; hint.hidden = false;
                           setState('поток прерван — нужен код доступа', false); };
}

async function press(key) {
  const response = await fetch('/tv/key', {method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({key: key})});
  const data = await response.json();
  if (data.answer) setState(String(data.answer).slice(0, 90), true);
  if (data.action === 'voice' && data.listening) {
    document.body.classList.add('listening');
    setState('говорите — слушаю', true);
  } else {
    document.body.classList.remove('listening');
  }
}

async function listenOnComputer() {
  document.body.classList.add('listening');
  setState('говорите в микрофон компьютера', true);
  try {
    const response = await fetch('/tv/listen', {method: 'POST'});
    const data = await response.json();
    document.body.classList.remove('listening');
    setState(data.text ? '«' + data.text + '»' : 'не расслышал', !!data.text);
    document.getElementById('heard');
  } catch (error) {
    document.body.classList.remove('listening');
    setState('микрофон недоступен', false);
  }
}

/* The TV remote's microphone belongs to the TV assistant, not to a page: use the browser's
   speech recognition when the TV browser has it, otherwise the computer's microphone. */
function speakFromRemote() {
  const Recognizer = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Recognizer) { listenOnComputer(); return; }
  const recognizer = new Recognizer();
  recognizer.lang = 'ru-RU';
  recognizer.interimResults = false;
  document.body.classList.add('listening');
  setState('говорите в пульт', true);
  recognizer.onresult = async (event) => {
    const text = event.results[0][0].transcript;
    document.body.classList.remove('listening');
    setState('«' + text + '»', true);
    await fetch('/tv/voice', {method: 'POST', headers: {'Content-Type': 'application/json'},
                              body: JSON.stringify({text: text})});
  };
  recognizer.onerror = () => { document.body.classList.remove('listening'); listenOnComputer(); };
  recognizer.start();
}

/* TV browsers report the remote as keyboard keys. */
const KEYS = ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Enter', 'Back', 'GoBack',
              'BrowserBack', 'Escape', 'Home', 'MediaPlayPause', 'MediaTrackNext',
              'MediaTrackPrevious', ' '];
document.addEventListener('keydown', (event) => {
  if (!KEYS.includes(event.key)) return;
  event.preventDefault();
  if (event.key === 'Enter' || event.key === ' ') { speakFromRemote(); return; }
  press(event.key);
});

const events = new EventSource('/events');
events.onmessage = (message) => {
  try {
    const data = JSON.parse(message.data);
    if (data.type === 'speak') setState(data.text, true);
    if (data.type === 'transcript') setState('«' + data.text + '»', true);
    if (data.type === 'tv') { if (data.stream) startStream(); else {
      stream.hidden = true; hint.hidden = false; setState('поток остановлен', false); } }
    if (data.type === 'continuous') {
      const mic = document.getElementById('mic');
      mic.textContent = data.on ? ('без рук: слушаю ' + (data.deviceId ? 'выбранный микрофон' : 'микрофон'))
                                : 'без рук: выключено';
      mic.style.color = data.on ? '#6ee7a8' : '#6f8296';
    }
  } catch (error) { /* not a data event */ }
};
events.onopen = () => setState('подключено', true);
fetch('/tv/state').then((r) => r.json()).then((data) => {
  if (data.stream) startStream();
  const mic = document.getElementById('mic');
  mic.textContent = data.continuous ? ('без рук: слушаю' + (data.deviceId ? ' выбранный микрофон' : ''))
                                    : 'без рук: выключено';
  mic.style.color = data.continuous ? '#6ee7a8' : '#6f8296';
});
</script>
</body>
</html>
"""


def mjpeg_headers(boundary: str = "archicadframe") -> tuple[bytes, bytes]:
    """Headers of an MJPEG response and the per-frame part that precedes every JPEG."""
    head = (f"HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary={boundary}\r\n"
            "Cache-Control: no-cache, no-store\r\nConnection: close\r\nPragma: no-cache\r\n\r\n")
    part = (f"--{boundary}\r\nContent-Type: image/jpeg\r\nContent-Length: ".encode())
    return head.encode(), part


__all__ = [
    "CONNECT_PANEL",
    "DISPLAY_MODES",
    "KEY_ACTIONS",
    "MENU_ACTIONS",
    "TVError",
    "TVStream",
    "TV_MAC_ENV",
    "arp_entries",
    "display_switch",
    "find_tv",
    "lan_addresses",
    "mjpeg_headers",
    "open_connect_panel",
    "remote_action",
    "remote_keys",
    "tv_page",
    "tv_url",
]
