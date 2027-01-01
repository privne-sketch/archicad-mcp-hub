"""Local voice bridge: the browser is the microphone and the speaker.

Why a browser
-------------
An MCP server runs as a background process and cannot count on a microphone stack being
installed: PortAudio is missing on many Linux machines, Windows needs another API again.
The browser has already solved this. Chrome, Edge and Safari expose

* ``webkitSpeechRecognition`` — speech to text (Chrome and Edge send the audio to the
  browser vendor's speech service; the page asks for the microphone permission first),
* ``speechSynthesis`` — text to speech through the operating system's own voices.

The bridge is a small HTTP server. It serves a push-to-talk page, pushes work to every
open page over server-sent events and receives their answers. ``archicad_voice_ask``
speaks a question and waits for the spoken reply; ``archicad-hub voice`` prints what the
user dictates and copies it to the clipboard.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import queue
import secrets
import ssl
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

DEFAULT_LANG = "ru-RU"
SSE_PING_SECONDS = 15.0
SESSION_COOKIE = "archicad_session"
SESSION_SECONDS = 30 * 24 * 3600
PAIR_SECONDS = 10 * 60
MAX_SESSIONS = 24
MAX_FAILURES = 5
LOCK_SECONDS = 30.0
CODE_FILE = Path("~/.archicad-mcp-hub/bridge.code").expanduser()


def bridge_code() -> str:
    """The code the room must type, from ``ARCHICAD_MCP_BRIDGE_CODE`` or ``bridge.code``.

    It is never stored in the repository: the server keeps it in its environment or in a file
    with the user's permissions only, and the phone keeps a session cookie.
    """
    code = os.environ.get("ARCHICAD_MCP_BRIDGE_CODE", "").strip()
    if code:
        return code
    try:
        return CODE_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _stamp(code: str) -> str:
    """A fingerprint of the code: sessions die with it when the code changes."""
    return hashlib.sha256((code or "").encode("utf-8")).hexdigest()[:32]


def save_bridge_code(code: str) -> Path:
    """Remember the code for the next start (``archicad-hub mobile --code``)."""
    CODE_FILE.parent.mkdir(parents=True, exist_ok=True)
    CODE_FILE.write_text(code.strip() + "\n", encoding="utf-8")
    try:
        CODE_FILE.chmod(0o600)
    except OSError:  # pragma: no cover - Windows has no chmod
        pass
    return CODE_FILE


class VoiceError(RuntimeError):
    """The voice bridge could not do what was asked (no page, busy port, no browser)."""


PAGE = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Голос Archicad</title>
<style>
  :root { color-scheme: dark; }
  body { margin: 0; min-height: 100vh; display: flex; flex-direction: column;
         align-items: center; justify-content: center; gap: 18px; background: #101418;
         color: #e8edf2; font: 18px/1.45 -apple-system, "Segoe UI", Roboto, sans-serif; }
  h1 { font-size: 22px; font-weight: 600; margin: 0; }
  #state { min-height: 24px; color: #8fa3b5; }
  body.online #state { color: #6ee7a8; }
  #talk { width: 220px; height: 220px; border-radius: 50%; border: 2px solid #2f3b47;
          background: #1b232c; color: #e8edf2; font-size: 20px; cursor: pointer;
          transition: transform .08s ease, background .12s ease; }
  #talk:active { transform: scale(.96); background: #233040; }
  #talk.recording { background: #7c2d2d; border-color: #e05d5d; }
  #last { max-width: 720px; min-height: 28px; padding: 0 20px; text-align: center;
          color: #c9d6e2; }
  small { color: #6f8296; max-width: 620px; text-align: center; padding: 0 20px; }
  #mics { display: flex; flex-direction: column; align-items: center; gap: 8px; }
  #mics label { color: #8fa3b5; font-size: 15px; }
  #mics small { max-width: 560px; line-height: 1.35; }
  #mic { background: #141b23; color: #e8edf2; border: 1px solid #2f3b47; border-radius: 8px;
         padding: 8px 10px; font: inherit; max-width: 420px; }
  #level { font-size: 15px; color: #6f8296; min-height: 20px; }
  #level.live { color: #6ee7a8; }
  #handsfree { background: #1b232c; color: #e8edf2; border: 1px solid #2f3b47;
               border-radius: 999px; padding: 10px 18px; font: inherit; cursor: pointer; }
  #handsfree.on { background: #7c2d2d; border-color: #e05d5d; }
  body.handsfree #talk { border-color: #e05d5d; }
</style>
</head>
<body>
<h1>Голосовой ввод для Archicad</h1>
<div id="state">Подключение…</div>
<button id="talk" title="Нажмите и говорите">Нажмите и говорите</button>
<div id="mics">
  <label for="mic">Микрофон</label>
  <select id="mic" title="Устройство записи"></select>
  <div id="level">уровень: —</div>
  <button id="handsfree">Без рук: выкл</button>
  <small id="micnote">Распознавание слушает микрофон по умолчанию из настроек звука
  (поставьте там приёмник DJI или другой внешний микрофон). Уровень показывает, какой
  микрофон реально слышит комнату.</small>
</div>
<div id="last"></div>
<small>Chrome или Edge. Пробел тоже начинает запись. Сказанное печатается в терминале
и попадает в буфер обмена.</small>
<script>
const lang = new URLSearchParams(location.search).get("lang") || "ru-RU";
const state = document.getElementById("state");
const last = document.getElementById("last");
const talk = document.getElementById("talk");
const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
let recording = false;

function setState(text) {
  state.textContent = text;
  talk.classList.toggle("recording", recording);
}

function speak(text, done) {
  if (!window.speechSynthesis) { if (done) done(); return; }
  window.speechSynthesis.cancel();
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.lang = lang;
  utterance.rate = 1.0;
  utterance.onend = () => { if (done) done(); };
  utterance.onerror = () => { if (done) done(); };
  window.speechSynthesis.speak(utterance);
}

function recognize(onText) {
  if (!Recognition) {
    setState("Этот браузер не распознаёт речь. Откройте страницу в Chrome или Edge.");
    return;
  }
  const recognition = new Recognition();
  recognition.lang = lang;
  recognition.interimResults = false;
  recognition.maxAlternatives = 1;
  recognition.onstart = () => { recording = true; setState("Слушаю…"); };
  recognition.onresult = (event) => {
    const text = event.results[0][0].transcript.trim();
    recording = false;
    setState("Готов");
    last.textContent = text;
    if (text && onText) onText(text);
  };
  recognition.onerror = (event) => { recording = false; setState("Не расслышал: " + event.error); };
  recognition.onend = () => { recording = false; setState("Готов"); };
  recognition.start();
}

function post(path, body) {
  return fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {})
  }).catch(() => {});
}

/* --- Microphones ---------------------------------------------------------- *
 * SpeechRecognition listens to the system's default input and cannot be pointed
 * at a device, so the point of the picker is proof: the meter shows which device
 * actually hears the room. A wireless receiver (DJI Mic Mini, Rode, a USB mic)
 * is chosen as the default recording device in the OS sound settings. */
const micSelect = document.getElementById("mic");
const levelText = document.getElementById("level");
const handsfreeButton = document.getElementById("handsfree");
let audioContext = null;
let analyser = null;
let levelTimer = null;
let stream = null;
let handsfree = false;
let handsfreeRecognition = null;

async function refreshDevices() {
  if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) {
    levelText.textContent = "браузер не отдаёт список микрофонов";
    return;
  }
  try {
    /* Permission first: without it the labels are empty. */
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    audioContext = audioContext || new (window.AudioContext || window.webkitAudioContext)();
    if (audioContext.state === "suspended") audioContext.resume();
    const devices = await navigator.mediaDevices.enumerateDevices();
    const inputs = devices.filter((device) => device.kind === "audioinput");
    const known = inputs.filter((device) => device.label);
    micSelect.innerHTML = "";
    inputs.forEach((device, index) => {
      const option = document.createElement("option");
      option.value = device.deviceId;
      option.textContent = device.label || ("микрофон " + (index + 1));
      micSelect.appendChild(option);
    });
    post("/devices", { devices: inputs.map((device, index) => ({
      deviceId: device.deviceId, label: device.label || ("микрофон " + (index + 1)),
      kind: "capture", level: known.length ? 0 : null })) });
    watchLevel(micSelect.value);
  } catch (error) {
    levelText.textContent = "нет доступа к микрофону: " + error.name;
  }
}

async function watchLevel(deviceId) {
  if (levelTimer) { clearInterval(levelTimer); levelTimer = null; }
  if (stream) { stream.getTracks().forEach((track) => track.stop()); stream = null; }
  try {
    stream = await navigator.mediaDevices.getUserMedia(
      { audio: deviceId ? { deviceId: { exact: deviceId } } : true });
    const source = audioContext.createMediaStreamSource(stream);
    analyser = audioContext.createAnalyser();
    analyser.fftSize = 512;
    source.connect(analyser);
    const buffer = new Uint8Array(analyser.fftSize);
    levelTimer = setInterval(() => {
      analyser.getByteTimeDomainData(buffer);
      let sum = 0;
      for (const value of buffer) { const sample = (value - 128) / 128; sum += sample * sample; }
      const rms = Math.sqrt(sum / buffer.length);
      const percent = Math.min(100, Math.round(rms * 400));
      levelText.textContent = "уровень: " + (percent < 1 ? "—" : percent + "%");
      levelText.classList.toggle("live", percent >= 2);
      post("/devices", { devices: [{ deviceId: deviceId, level: percent, kind: "capture" }] });
    }, 400);
  } catch (error) {
    levelText.textContent = "этот микрофон недоступен: " + error.name;
  }
}

function setHandsFree(on, announce = true) {
  handsfree = !!on;
  document.body.classList.toggle("handsfree", handsfree);
  handsfreeButton.classList.toggle("on", handsfree);
  handsfreeButton.textContent = "Без рук: " + (handsfree ? "вкл" : "выкл");
  if (handsfree && !handsfreeRecognition) startHandsFree();
  if (!handsfree && handsfreeRecognition) {
    try { handsfreeRecognition.stop(); } catch (error) { /* already stopped */ }
    handsfreeRecognition = null;
    setState("Готов");
  }
  /* The page that was told to switch must not tell the bridge back: that would echo. */
  if (announce) post("/tv/continuous", { on: handsfree, deviceId: micSelect.value });
}

function startHandsFree() {
  if (!Recognition) {
    setState("Этот браузер не распознаёт речь. Откройте страницу в Chrome или Edge.");
    setHandsFree(false);
    return;
  }
  handsfreeRecognition = new Recognition();
  handsfreeRecognition.lang = lang;
  handsfreeRecognition.continuous = true;
  handsfreeRecognition.interimResults = false;
  handsfreeRecognition.maxAlternatives = 1;
  handsfreeRecognition.onstart = () => setState("Без рук: слушаю");
  handsfreeRecognition.onresult = (event) => {
    for (let index = event.resultIndex; index < event.results.length; index += 1) {
      if (event.results[index].isFinal) {
        const text = event.results[index][0].transcript.trim();
        if (text) { last.textContent = text; post("/tv/voice", { text }); }
      }
    }
  };
  handsfreeRecognition.onerror = (event) => {
    if (event.error !== "no-speech") setState("Без рук: " + event.error);
  };
  handsfreeRecognition.onend = () => { if (handsfree) startHandsFree(); };
  try { handsfreeRecognition.start(); } catch (error) { setState("Без рук: " + error.name); }
}

micSelect.addEventListener("change", () => watchLevel(micSelect.value));
handsfreeButton.addEventListener("click", () => setHandsFree(!handsfree));
refreshDevices();

const events = new EventSource("/events");
events.onopen = () => { document.body.classList.add("online"); setState("Готов"); };
events.onerror = () => {
  document.body.classList.remove("online");
  setState("Нет связи с мостом — перезапустите archicad-hub voice");
};
events.onmessage = (event) => {
  const message = JSON.parse(event.data);
  if (message.type === "speak") {
    speak(message.text);
  } else if (message.type === "listen") {
    recognize((text) => post("/result", { id: message.id, text }));
  } else if (message.type === "ask") {
    speak(message.text, () => recognize((text) => post("/result", { id: message.id, text })));
  } else if (message.type === "continuous") {
    setHandsFree(!!message.on, false);
  }
};

talk.addEventListener("pointerdown", (event) => {
  event.preventDefault();
  recognize((text) => post("/transcript", { text }));
});
window.addEventListener("keydown", (event) => {
  if (event.code !== "Space" || recording) return;
  event.preventDefault();
  recognize((text) => post("/transcript", { text }));
});
</script>
</body>
</html>
"""


class Bridge:
    """HTTP server that relays speech events between the agent and the browser page."""

    def __init__(self, host: str = "127.0.0.1", port: int = 8766, lang: str = DEFAULT_LANG,
                 ping_seconds: float = SSE_PING_SECONDS, code: str = "",
                 certfile: str = "", keyfile: str = "") -> None:
        self.host = host
        self.port = int(port)
        self.lang = lang
        self.ping_seconds = ping_seconds
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._clients: set[queue.Queue] = set()
        self._pending: dict[str, tuple[threading.Event, dict[str, Any]]] = {}
        self._transcripts: queue.Queue[str] = queue.Queue()
        # The TV channel: a stream of the Archicad window and the remote's key presses.
        self._tv_lock = threading.Lock()
        self._tv_stream = None
        self._tv_h264 = None
        self._tv_remote: queue.Queue = queue.Queue()
        # Microphones and hands-free mode: the page reports what it sees and hears.
        self._devices: dict[str, dict[str, Any]] = {}
        self._continuous = False
        self._device_id = ""
        # When an agent last asked for a phrase: the phone shows «агент слушает» from this.
        self._last_poll = 0.0
        # The door: a code from the server, session cookies on the phone and the TV, and
        # short-lived pairing tokens for a television that has no keyboard.
        self._code = code or bridge_code()
        self._stamp = _stamp(self._code)
        self._sessions: dict[str, tuple[float, str]] = {}
        self._pairs: dict[str, tuple[float, str]] = {}
        self._failures: dict[str, tuple[int, float]] = {}
        self._certfile = certfile
        self._keyfile = keyfile

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> Bridge:
        if self._server is not None:
            return self
        try:
            server = ThreadingHTTPServer((self.host, self.port), _Handler)
        except OSError as exc:
            raise VoiceError(
                f"Cannot listen on {self.host}:{self.port} ({exc}). "
                "Set ARCHICAD_MCP_VOICE_PORT to a free port."
            ) from exc
        server.daemon_threads = True
        server.bridge = self  # type: ignore[attr-defined]
        if self._certfile and self._keyfile:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(self._certfile, self._keyfile)
            server.socket = context.wrap_socket(server.socket, server_side=True)
        self._server = server
        self.port = server.server_address[1]
        self._thread = threading.Thread(
            target=server.serve_forever, name="archicad-voice-bridge", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is None:
            return
        server.shutdown()
        server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None

    @property
    def running(self) -> bool:
        return self._server is not None

    @property
    def scheme(self) -> str:
        return "https" if self._certfile and self._keyfile else "http"

    @property
    def url(self) -> str:
        return f"{self.scheme}://{self.host}:{self.port}"

    # ------------------------------------------------------------------- state
    def clients(self) -> int:
        with self._lock:
            return len(self._clients)

    def status(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "bridge": self.url if self.running else None,
            "clients": self.clients(),
            "pending": len(self._pending),
            "lang": self.lang,
            "continuous": self._continuous,
            "devices": self.devices(),
            "auth": bool(self._code),
        }

    # --------------------------------------------------------------- the door
    def auth_required(self) -> bool:
        """Does the room have to type a code before the bridge listens to it?"""
        return bool(self._code)

    def login(self, code: str, token: str = "") -> dict[str, Any]:
        """Exchange the code (or a pairing token) for a session cookie."""
        now = time.time()
        self._sessions = {key: slot for key, slot in self._sessions.items() if slot[0] > now}
        self._pairs = {key: slot for key, slot in self._pairs.items() if slot[0] > now}
        if not self._code:
            return {"ok": True, "token": "", "required": False}
        if token and self._pairs.pop(token, None):
            passed = True
        else:
            # Constant time: a guess must not be faster to confirm than to refute.
            passed = hmac.compare_digest((code or "").strip().encode("utf-8"),
                                         self._code.encode("utf-8"))
        if not passed:
            return {"ok": False, "required": True}
        session = secrets.token_urlsafe(32)
        self._sessions[session] = (now + SESSION_SECONDS, self._stamp)
        while len(self._sessions) > MAX_SESSIONS:
            del self._sessions[min(self._sessions, key=lambda key: self._sessions[key][0])]
        return {"ok": True, "token": session, "required": True}

    def pair_token(self, token: str) -> bool:
        """Spend a pairing token on one request: a player has no cookies to keep."""
        slot = self._pairs.pop(token or "", None)
        if not slot:
            return False
        return slot[0] > time.time() and slot[1] == self._stamp

    def rotate_code(self, code: str) -> None:
        """A new code, and every session and pairing token dies with the old one."""
        self._code = code or ""
        self._stamp = _stamp(self._code)
        self._sessions.clear()
        self._pairs.clear()
        self._failures.clear()

    def logout(self, token: str) -> bool:
        return self._sessions.pop(token or "", None) is not None

    def check(self, token: str) -> bool:
        slot = self._sessions.get(token or "")
        if not slot:
            return False
        if slot[0] <= time.time() or slot[1] != self._stamp:
            self._sessions.pop(token or "", None)
            return False
        return True

    def issue_pair(self) -> str:
        """A single-use token for a television with no keyboard: valid for ten minutes."""
        token = secrets.token_urlsafe(24)
        self._pairs[token] = (time.time() + PAIR_SECONDS, self._stamp)
        while len(self._pairs) > MAX_SESSIONS:
            del self._pairs[min(self._pairs, key=lambda key: self._pairs[key][0])]
        return token

    def locked(self, address: str) -> bool:
        failures = self._failures.get(address)
        return bool(failures and failures[0] >= MAX_FAILURES and failures[1] > time.time())

    def failed(self, address: str) -> None:
        count = self._failures.get(address, (0, 0.0))[0]
        self._failures[address] = (count + 1, time.time() + LOCK_SECONDS)

    def forgiven(self, address: str) -> None:
        self._failures.pop(address, None)

    # ------------------------------------------------------------------- events
    def _subscribe(self) -> queue.Queue:
        client: queue.Queue = queue.Queue()
        with self._lock:
            self._clients.add(client)
        return client

    def _unsubscribe(self, client: queue.Queue) -> None:
        with self._lock:
            self._clients.discard(client)

    def _publish(self, event: dict[str, Any]) -> int:
        with self._lock:
            clients = list(self._clients)
        for client in clients:
            client.put(event)
        return len(clients)

    def speak(self, text: str) -> dict[str, Any]:
        if not text.strip():
            raise VoiceError("text is empty.")
        if not self.clients():
            raise VoiceError(
                f"No browser page is connected. Open {self.url} in Chrome or Edge, "
                "allow the microphone, then try again."
            )
        self._publish({"type": "speak", "text": text})
        return {"ok": True, "chars": len(text), "clients": self.clients(), "bridge": self.url}

    def listen(self, timeout_s: float = 30.0, request_id: str | None = None) -> dict[str, Any]:
        if not self.clients():
            raise VoiceError(
                f"No browser page is connected. Open {self.url} in Chrome or Edge, "
                "allow the microphone, then try again."
            )
        self._last_poll = time.time()
        request_id = request_id or uuid.uuid4().hex
        done: threading.Event = threading.Event()
        slot: dict[str, Any] = {"text": ""}
        self._pending[request_id] = (done, slot)
        self._publish({"type": "listen", "id": request_id, "lang": self.lang})
        answered = done.wait(timeout=max(0.1, timeout_s))
        self._pending.pop(request_id, None)
        return {
            "ok": answered,
            "id": request_id,
            "text": slot["text"] or "",
            "timedOut": not answered,
        }

    def ask(self, question: str, timeout_s: float = 60.0,
            request_id: str | None = None) -> dict[str, Any]:
        if not question.strip():
            raise VoiceError("question is empty.")
        if not self.clients():
            raise VoiceError(
                f"No browser page is connected. Open {self.url} in Chrome or Edge, "
                "allow the microphone, then try again."
            )
        self._last_poll = time.time()
        request_id = request_id or uuid.uuid4().hex
        done: threading.Event = threading.Event()
        slot: dict[str, Any] = {"text": ""}
        self._pending[request_id] = (done, slot)
        self._publish({"type": "ask", "id": request_id, "text": question, "lang": self.lang})
        answered = done.wait(timeout=max(0.1, timeout_s))
        self._pending.pop(request_id, None)
        return {
            "ok": answered,
            "id": request_id,
            "question": question,
            "answer": slot["text"] or "",
            "timedOut": not answered,
        }

    def resolve(self, request_id: str | None, text: str) -> bool:
        if not request_id or request_id not in self._pending:
            return False
        done, slot = self._pending[request_id]
        slot["text"] = (text or "").strip()
        done.set()
        return True

    # --------------------------------------------------------------- dictation
    # ---------------------------------------------------------------------- TV
    def attach_stream(self, stream) -> None:
        """Serve ``stream`` (a :class:`archicad_mcp_hub.tv.TVStream`) at ``/stream.mjpg``."""
        with self._tv_lock:
            self._tv_stream = stream
        self._publish({"type": "tv", "stream": stream is not None})

    def stream(self):
        with self._tv_lock:
            return self._tv_stream

    def attach_h264(self, stream) -> None:
        """Serve ``stream`` (an :class:`archicad_mcp_hub.tv.H264Stream`) at ``/stream.mp4``."""
        with self._tv_lock:
            self._tv_h264 = stream

    def h264(self):
        with self._tv_lock:
            return self._tv_h264

    def remote_key(self, key: str) -> dict[str, Any]:
        """Remember a remote key press for the next ``/tv/key`` consumer."""
        entry = {"key": key, "at": time.time()}
        self._tv_remote.put(entry)
        return entry

    def next_remote_key(self, timeout: float = 0.0) -> dict[str, Any] | None:
        try:
            return self._tv_remote.get(timeout=timeout)
        except queue.Empty:
            return None

    def tv_state(self) -> dict[str, Any]:
        stream = self.stream()
        video = self.h264()
        return {"stream": stream is not None,
                "streamStatus": stream.status() if stream is not None else None,
                "video": video.status() if video is not None else None,
                "remoteKeys": len(self._tv_remote.queue),
                "continuous": self._continuous, "deviceId": self._device_id or None,
                "devices": self.devices()}

    # ---------------------------------------------------------------- microphone
    def report_devices(self, devices: list[dict]) -> list[dict]:
        """Remember what the page's microphones are, with the level it measured."""
        for item in devices or []:
            if not isinstance(item, dict):
                continue
            key = str(item.get("deviceId") or item.get("label") or "")
            if not key:
                continue
            entry = self._devices.setdefault(key, {"deviceId": key, "label": key,
                                                   "kind": "capture", "level": None})
            if item.get("label"):
                entry["label"] = str(item["label"])
            if item.get("level") is not None:
                entry["level"] = item["level"]
        return self.devices()

    def devices(self) -> list[dict]:
        return [dict(value) for value in self._devices.values()]

    def set_continuous(self, on: bool, device_id: str = "") -> dict[str, Any]:
        """Switch hands-free listening on the page and tell every open page about it."""
        self._continuous = bool(on)
        self._device_id = str(device_id or "")
        self._publish({"type": "continuous", "on": self._continuous,
                       "deviceId": self._device_id or None})
        return {"continuous": self._continuous, "deviceId": self._device_id or None,
                "clients": self.clients()}

    def push_transcript(self, text: str) -> None:
        if text and text.strip():
            self._transcripts.put(text.strip())

    def publish_chat(self, role: str, text: str, client: str = "") -> int:
        """Show a conversation line on every open page (the TV and the other phones)."""
        return self._publish({"type": "chat", "role": role, "text": text, "from": client or None})

    def next_transcript(self, timeout: float = 1.0) -> str | None:
        self._last_poll = time.time()
        try:
            return self._transcripts.get(timeout=max(0.05, timeout))
        except queue.Empty:
            return None


def _csp(nonce: str) -> str:
    """The page's contract with the browser: only its own code, only its own origin.
    A fresh nonce per response; the inline fallback keeps very old television browsers alive."""
    inline = f"'nonce-{nonce}' 'unsafe-inline'" if nonce else "'self' 'unsafe-inline'"
    # media-src admits blob: for one reason - the television page feeds the H.264 stream to a
    # <video> through Media Source, and a MediaSource is addressed as a blob: of its own page.
    return ("default-src 'self'; img-src 'self' data:; media-src 'self' blob:; "
            f"style-src {inline}; script-src {inline}; font-src 'self' data:; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'; "
            "object-src 'none'")


MAX_BODY = 1 << 20  # a phrase, a plan, a device list: nothing legitimate is a megabyte


class _Handler(BaseHTTPRequestHandler):
    body_error = 0
    server_version = "ArchicadBridge/2.0"
    sys_version = ""  # the bridge does not advertise the interpreter it runs on

    def version_string(self) -> str:
        return self.server_version  # no trailing interpreter version

    def log_message(self, *args: Any) -> None:  # noqa: D102 - keep the console quiet
        return

    # ------------------------------------------------------------------- output
    def _guard_headers(self, nonce: str = "") -> None:
        """The headers that make a page on the public internet hard to abuse."""
        self.send_header("Content-Security-Policy", _csp(nonce))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")

    def _json(self, code: int, payload: dict[str, Any],
              cookie: str | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._guard_headers()
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    # ---------------------------------------------------------------- the door
    def _session_cookie(self) -> str:
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == SESSION_COOKIE:
                return value.strip()
        return ""

    def _address(self) -> str:
        return self.client_address[0] if self.client_address else ""

    def _local(self) -> bool:
        """The agent talks to the bridge from this machine: it has already passed the door."""
        return self._address() in ("127.0.0.1", "::1")

    def _authorized(self) -> bool:
        bridge = self.server.bridge  # type: ignore[attr-defined]
        if not bridge.auth_required() or self._local():
            return True
        return bridge.check(self._session_cookie())

    def _deny(self) -> None:
        self._json(401, {"ok": False, "error": "Нужен код доступа к мосту",
                         "auth": True})

    def _origin_allowed(self) -> bool:
        """A page from another origin must not drive this bridge (DNS rebinding, CSRF)."""
        origin = self.headers.get("Origin")
        if not origin:
            return True
        return urlparse(origin).netloc.lower() == (self.headers.get("Host") or "").lower()

    def _secure(self) -> bool:
        """True when the phone reached the bridge over TLS, directly or through a proxy."""
        return (self.server.bridge.scheme == "https"  # type: ignore[attr-defined]
                or self.headers.get("X-Forwarded-Proto", "").lower() == "https")

    def _page(self, body: bytes | None = None, content_type: str = "text/html; charset=utf-8") -> None:
        body = body if body is not None else PAGE.encode("utf-8")
        nonce = ""
        if content_type.startswith("text/html"):
            nonce = secrets.token_urlsafe(18)
            for tag in (b"<script>", b"<style>"):
                body = body.replace(tag, tag[:-1] + f' nonce="{nonce}">'.encode(), 1)
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self._guard_headers(nonce)
        self.end_headers()
        self.wfile.write(body)

    def _stream(self) -> None:
        """MJPEG of the Archicad window: one JPEG per frame, until the page disconnects."""
        from . import tv as tv_module

        stream = self.server.bridge.stream()  # type: ignore[attr-defined]
        if stream is None:
            self._json(409, {"ok": False, "error": "stream is not running",
                             "hint": "archicad_tv_stream(action='start')"})
            return
        head, part = tv_module.mjpeg_headers()
        stream.clients += 1
        try:
            self.wfile.write(head)
            self.wfile.flush()
            while True:
                frame = stream.frame(timeout=5.0)
                if frame is None:
                    continue
                data, _ = frame
                self.wfile.write(part + str(len(data)).encode() + b"\r\n\r\n" + data + b"\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            stream.clients = max(0, stream.clients - 1)

    def _stream_mp4(self) -> None:
        """H.264 of the Archicad window: ffmpeg's fragmented MP4, until the page disconnects."""
        video = self.server.bridge.h264()  # type: ignore[attr-defined]
        if video is None or not video.available:
            self._json(409, {"ok": False, "error": "H.264 is not available on this computer",
                             "hint": "install ffmpeg, or open /stream.mjpg"})
            return
        source = video.open()
        if source is None:
            self._json(503, {"ok": False, "error": video.last_error or "ffmpeg did not start",
                             "hint": "open /stream.mjpg"})
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            while True:
                chunk = source.read(16384)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            video.close()

    def _events(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        client = self.server.bridge._subscribe()  # type: ignore[attr-defined]
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while True:
                try:
                    event = client.get(timeout=self.server.bridge.ping_seconds)  # type: ignore[attr-defined]
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                data = json.dumps(event, ensure_ascii=False)
                self.wfile.write(f"data: {data}\n\n".encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.server.bridge._unsubscribe(client)  # type: ignore[attr-defined]

    # -------------------------------------------------------------------- input
    def do_GET(self) -> None:  # noqa: N802 - http.server API
        parsed = urlparse(self.path)
        path = parsed.path
        public = {"/", "/health", "/status", "/mobile", "/tv", "/demo/tv"}
        allowed = path in public or self._authorized()
        if not allowed and path in ("/stream.mjpg", "/stream.mp4"):
            # A television's player fetches the stream without cookies: it shows a pairing
            # token in the address instead, once.
            token = parse_qs(parsed.query).get("token", [""])[0]
            allowed = bool(token) and self.server.bridge.pair_token(token)  # type: ignore[attr-defined]
        if not allowed:
            self._deny()
            return
        if path == "/":
            self._page()
        elif path in ("/health", "/status"):
            self._json(200, self.server.bridge.status())  # type: ignore[attr-defined]
        elif path == "/events":
            self._events()
        elif path == "/tv":
            from . import tv as tv_module

            self._page(tv_module.tv_page().encode("utf-8"))
        elif path == "/demo/tv":
            from . import tv as tv_module

            self._page(tv_module.test_card().encode("utf-8"))
        elif path == "/stream.mjpg":
            self._stream()
        elif path == "/stream.mp4":
            self._stream_mp4()
        elif path == "/tv/state":
            self._json(200, self.server.bridge.tv_state())  # type: ignore[attr-defined]
        elif path == "/devices":
            self._json(200, {"devices": self.server.bridge.devices()})  # type: ignore[attr-defined]
        elif path == "/mobile":
            from . import mobile as mobile_module

            self._page(mobile_module.page().encode("utf-8"))
        elif path == "/mobile/state":
            from . import mobile as mobile_module

            self._json(200, mobile_module.state(  # type: ignore[attr-defined]
                self.server.bridge, self.headers.get("Host", ""),
                self.headers.get("X-Forwarded-Proto", "")))
        elif path == "/mobile/discovery":
            from . import mobile as mobile_module

            self._json(200, mobile_module.discovery(
                host=self.headers.get("Host", ""),
                scheme=self.headers.get("X-Forwarded-Proto", "")))
        elif path == "/next":
            try:
                timeout = float(parse_qs(urlparse(self.path).query).get("timeout", ["1"])[0])
            except ValueError:
                timeout = 1.0
            self._json(200, {"text": self.server.bridge.next_transcript(timeout)})  # type: ignore[attr-defined]
        else:
            self._json(404, {"ok": False, "error": "not found"})

    def _login(self, code: str, token: str) -> None:
        bridge = self.server.bridge  # type: ignore[attr-defined]
        address = self._address()
        if bridge.locked(address):
            self._json(429, {"ok": False, "error": "Слишком много попыток: подождите полминуты"})
            return
        answer = bridge.login(str(code or ""), str(token or ""))
        if not answer["ok"]:
            bridge.failed(address)
            time.sleep(0.35)  # a code is typed by a person, not guessed at line speed
            self._json(401, {"ok": False, "error": "Неверный код", "auth": True})
            return
        bridge.forgiven(address)
        cookie = ""
        if answer["token"]:
            cookie = (f"{SESSION_COOKIE}={answer['token']}; Path=/; Max-Age={SESSION_SECONDS}; "
                      "HttpOnly; SameSite=Strict"
                      + ("; Secure" if self._secure() else ""))
        self._json(200, {"ok": True, "required": answer["required"]}, cookie=cookie)

    def _body(self) -> dict[str, Any]:
        """The request body, capped: a phrase is small, and a bridge has no room for more."""
        self.body_error = 0
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.body_error = 400
            return {}
        if length > MAX_BODY:
            self._drain(length)
            self.body_error = 413
            return {}
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            payload = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            self.body_error = 400
            return {}
        if not isinstance(payload, dict):
            self.body_error = 400
            return {}
        return payload

    def _drain(self, length: int) -> None:
        """Read a refused body off the wire, so the client hears the refusal."""
        remaining = min(length, MAX_BODY * 8)
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 65536))
            if not chunk:
                break
            remaining -= len(chunk)

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        bridge = self.server.bridge  # type: ignore[attr-defined]
        path = urlparse(self.path).path
        if not self._origin_allowed():
            self._json(403, {"ok": False, "error": "Запрос из другого источника отклонён"})
            return
        if "application/json" not in (self.headers.get("Content-Type") or "").lower():
            self._json(415, {"ok": False, "error": "Нужен Content-Type: application/json"})
            return
        payload = self._body()
        if self.body_error:
            self._json(self.body_error, {"ok": False, "error": (
                "Слишком большой запрос" if self.body_error == 413 else "Нужен JSON-объект")})
            return
        if path == "/mobile/login":
            self._login(payload.get("code", ""), payload.get("token", ""))
            return
        if path == "/mobile/logout":
            bridge.logout(self._session_cookie())
            self._json(200, {"ok": True},
                       cookie=f"{SESSION_COOKIE}=; Max-Age=0; Path=/; "
                              f"{'Secure; ' if self._secure() else ''}HttpOnly; SameSite=Strict")
            return
        if path not in ("/result", "/transcript", "/say", "/listen", "/ask", "/devices") \
                and not self._authorized():
            self._deny()
            return
        try:
            if path == "/mobile/pair":
                pair = bridge.issue_pair()
                self._json(200, {"ok": True, "token": pair, "path": f"/tv?code={pair}",
                                 "note": "Ссылка для телевизора: действует 10 минут, один раз."})
            elif path == "/result":
                resolved = bridge.resolve(payload.get("id"), payload.get("text", ""))
                self._json(200 if resolved else 404, {"ok": resolved})
            elif path == "/transcript":
                bridge.push_transcript(payload.get("text", ""))
                self._json(200, {"ok": True})
            elif path == "/say":
                self._json(200, bridge.speak(payload.get("text", "")))
            elif path == "/listen":
                self._json(200, bridge.listen(float(payload.get("timeout_s", 30)),
                                              payload.get("id")))
            elif path == "/ask":
                self._json(200, bridge.ask(payload.get("question", ""),
                                           float(payload.get("timeout_s", 60)),
                                           payload.get("id")))
            elif path == "/devices":
                self._json(200, {"devices": bridge.report_devices(payload.get("devices") or [])})
            elif path == "/mobile/chat":
                from . import mobile as mobile_module

                try:
                    self._json(200, mobile_module.chat(
                        bridge, str(payload.get("text", "")),
                        str(payload.get("client", ""))))
                except mobile_module.MobileError as exc:
                    self._json(400, {"ok": False, "error": str(exc)})
            elif path == "/mobile/voice":
                from . import mobile as mobile_module

                try:
                    self._json(200, mobile_module.voice(str(payload.get("text", ""))))
                except mobile_module.MobileError as exc:
                    self._json(400, {"ok": False, "error": str(exc)})
            elif path == "/mobile/run":
                from . import mobile as mobile_module

                try:
                    self._json(200, mobile_module.run(payload))
                except mobile_module.MobileError as exc:
                    self._json(400, {"ok": False, "error": str(exc)})
            elif path == "/mobile/tv":
                from . import mobile as mobile_module

                try:
                    self._json(200, mobile_module.tv_action(bridge, str(payload.get("action", ""))))
                except mobile_module.MobileError as exc:
                    self._json(400, {"ok": False, "error": str(exc)})
            elif path == "/tv/continuous":
                self._json(200, bridge.set_continuous(bool(payload.get("on")),
                                                      str(payload.get("deviceId", ""))))
            elif path == "/tv/key":
                self._json(200, bridge.remote_key(str(payload.get("key", ""))))
            elif path == "/tv/voice":
                text = str(payload.get("text", "")).strip()
                if text:
                    bridge.push_transcript(text)
                    bridge._publish({"type": "transcript", "text": text})
                self._json(200 if text else 400, {"ok": bool(text), "chars": len(text)})
            elif path == "/tv/listen":
                self._json(200, bridge.listen(float(payload.get("timeout_s", 30))))
            else:
                self._json(404, {"ok": False, "error": "not found"})
        except VoiceError as exc:
            self._json(409, {"ok": False, "error": str(exc), "bridge": bridge.url})
        except (TypeError, ValueError) as exc:
            self._json(400, {"ok": False, "error": str(exc)})
