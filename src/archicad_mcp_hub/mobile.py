"""The phone in the room: a microphone, a screen with the plan, and the TV behind it.

The desk stays where it is - Archicad, the MCP server and the AI client run on the computer.
The phone joins the same network and becomes the remote the room was missing:

1. it finds the computer (an IP typed once, then checked against ``/health``) and the TV
   (``/mobile/discovery`` reads the computer's ARP table, so the TV is already known there);
2. it listens with its own microphone and sends the phrase to ``/mobile/voice``;
3. the bridge routes the phrase with the project's router and answers with a short spoken
   sentence plus the plan;
4. the phone shows the plan, the user confirms it, and ``/mobile/run`` executes the steps under
   the same policy as every other write;
5. ``/mobile/tv`` puts the Archicad workspace on the TV: Miracast from Windows or the MJPEG stream
   in the TV's browser.

The page in :data:`PAGE` is the whole client: it opens in any browser and inside the Android app's
WebView, where :class:`~archicad_mcp_hub.mobile.NativeSpeech` (the app's JavaScript interface)
replaces the browser's speech recognition with the phone's own.
"""

from __future__ import annotations

import os
from typing import Any

from . import tv as tv_module


class MobileError(RuntimeError):
    """The phone asked for something the bridge cannot do."""


VERSION = "1.0"


# --------------------------------------------------------------------------- #
# What the phone asks for
# --------------------------------------------------------------------------- #
def state(bridge) -> dict[str, Any]:
    """Everything the phone's first screen needs, in one call."""
    stream = bridge.stream() if bridge is not None else None
    port = int(os.environ.get("ARCHICAD_MCP_VOICE_PORT", "8766"))
    addresses = tv_module.lan_addresses()
    return {
        "server": {"bridge": bridge_url(bridge, addresses, port),
                   "clients": bridge.clients() if bridge is not None else 0,
                   "continuous": bool(getattr(bridge, "_continuous", False)),
                   "version": VERSION},
        "archicad": _archicad(),
        "tv": {"stream": stream.status() if stream is not None else None,
               "urls": [tv_module.tv_url(address, port) for address in addresses]},
        "mobile": {"page": "/mobile", "discovery": "/mobile/discovery"},
    }


def bridge_url(bridge, addresses: list[str] | None = None,
               port: int | None = None) -> str | None:
    """The bridge as a phone can reach it: a bound ``0.0.0.0`` is not an address."""
    if bridge is None:
        return None
    port = int(port or os.environ.get("ARCHICAD_MCP_VOICE_PORT", "8766"))
    if bridge.host not in ("0.0.0.0", "", "::"):
        return bridge.url
    addresses = tv_module.lan_addresses() if addresses is None else addresses
    return tv_module.bridge_url(addresses[0], port, "/mobile") if addresses else bridge.url


def _archicad() -> dict[str, Any]:
    """The running Archicad, without failing when there is none.

    ``ARCHICAD_MCP_PORT`` names the instance when the server was started for one; otherwise the
    usual ports are probed.
    """
    try:
        from . import archicad as archicad_module

        port = os.environ.get("ARCHICAD_MCP_PORT", "")
        if port.isdigit():
            instance = archicad_module.probe_port(archicad_module.DEFAULT_HOST, int(port))
            instances = [instance.to_dict()] if instance is not None else []
        else:
            instances = [found.to_dict() for found in archicad_module.discover()]
    except Exception:  # noqa: BLE001 - a phone must still open the page without Archicad
        instances = []
    return {"running": bool(instances), "instances": instances[:3]}


def discovery(arp_text: str = "", mac: str = "") -> dict[str, Any]:
    """The TV as the computer sees it: its address from the ARP table and the page to open."""
    from . import server

    port = int(os.environ.get("ARCHICAD_MCP_VOICE_PORT", "8766"))
    wanted = mac or os.environ.get(tv_module.TV_MAC_ENV, "")
    found = tv_module.find_tv(arp_text or server._arp_table(), wanted)
    addresses = tv_module.lan_addresses()
    return {
        "tv": found["tv"],
        "candidates": found["candidates"][:5],
        "mac": wanted or None,
        "urls": [tv_module.tv_url(address, port) for address in addresses],
        "note": found["note"],
        "hint": ("Откройте на телевизоре адрес из urls (или включите Miracast на компьютере): "
                 "там будет рабочее место Archicad."),
    }


def voice(text: str) -> dict[str, Any]:
    """Route one spoken phrase and answer with a sentence to speak and the plan to show."""
    phrase = (text or "").strip()
    if not phrase:
        raise MobileError("Фраза пустая: телефон не услышал слов.")
    from . import server

    plan = server._route(phrase)
    return {"text": phrase, "plan": plan, "spoken": spoken(plan)}


def spoken(plan: dict[str, Any]) -> str:
    """One short sentence about the plan, for the phone to speak aloud."""
    if not plan:
        return "Не расслышал. Повторите, пожалуйста."
    missing = plan.get("needsInput") or []
    if missing:
        return "Нужно уточнить: " + ", ".join(str(item).strip(" :") for item in missing) + "."
    path = plan.get("path")
    if path == "clarify":
        return "Уточните задачу: что сделать и с какими элементами?"
    name = plan.get("name") or plan.get("task") or ""
    if path == "tool":
        return f"Понял: {name}. Выполнить?"
    if path == "commands":
        return f"Понял: {name}. Выполнить?"
    if path == "script":
        return f"Для этого есть готовый сценарий {name}. Запустить?"
    if path == "menu":
        return f"Понял: {name}. Выполнить?"
    if path == "desktop":
        return "Это делается через интерфейс. Показать экран и действовать по картинке?"
    return f"Понял: {name}. Выполнить?"


def run(payload: dict[str, Any]) -> dict[str, Any]:
    """Execute the plan's steps under the server's policy (writes need ``confirm``)."""
    from . import server

    steps = payload.get("steps") or []
    if not isinstance(steps, list) or not steps:
        raise MobileError("В плане нет шагов для выполнения.")
    confirm = bool(payload.get("confirm"))
    dry_run = bool(payload.get("dry_run"))
    result = server._execute_steps(steps, port=int(payload.get("port") or 0),
                                   confirm=confirm, dry_run=dry_run)
    return {"ok": True, "steps": len(steps), "result": result}


def tv_action(bridge, action: str) -> dict[str, Any]:
    """Show the workspace on the TV or stop showing it."""
    key = (action or "").strip().casefold()
    if key in ("start", "stream"):
        stream = bridge.stream() if bridge is not None else None
        if stream is None:
            stream = tv_module.TVStream().start()
            bridge.attach_stream(stream)
        port = int(os.environ.get("ARCHICAD_MCP_VOICE_PORT", "8766"))
        return {"action": "start", "stream": stream.status(),
                "urls": [tv_module.tv_url(address, port) for address in tv_module.lan_addresses()]}
    if key in ("stop",):
        stream = bridge.stream() if bridge is not None else None
        if stream is not None:
            stream.stop()
            bridge.attach_stream(None)
        return {"action": "stop", "stream": None}
    if key in ("project", "miracast"):
        panel = tv_module.open_connect_panel()
        switched = tv_module.display_switch("duplicate")
        return {"action": "project", "panel": panel, "display": switched}
    if key in ("status", ""):
        stream = bridge.stream() if bridge is not None else None
        return {"action": "status", "stream": stream.status() if stream is not None else None}
    raise MobileError(f"Неизвестное действие '{action}'. Выберите: start, stop, project, status.")


# --------------------------------------------------------------------------- #
# The page: the whole phone client
# --------------------------------------------------------------------------- #
PAGE = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#10161d">
<title>Archicad · телефон</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; padding: 16px 16px calc(24px + env(safe-area-inset-bottom));
         background: #10161d; color: #e8edf2; font: 17px/1.45 -apple-system, Roboto, "Segoe UI",
         Arial, sans-serif; }
  h1 { font-size: 20px; margin: 0 0 4px; }
  .sub { color: #7d8fa1; font-size: 14px; margin-bottom: 14px; }
  .card { background: #18212b; border: 1px solid #26333f; border-radius: 16px;
          padding: 14px; margin-bottom: 12px; }
  .row { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
  .dot { width: 10px; height: 10px; border-radius: 50%; background: #4a5a6a; display: inline-block; }
  .dot.on { background: #6ee7a8; }
  .dot.off { background: #e05d5d; }
  button { font: inherit; color: #e8edf2; background: #22303d; border: 1px solid #2f3b47;
           border-radius: 12px; padding: 12px 14px; cursor: pointer; }
  button:active { transform: scale(.98); }
  button.primary { background: #1f6f4a; border-color: #2f9c6b; }
  button.danger { background: #7c2d2d; border-color: #e05d5d; }
  #mic { width: 100%; min-height: 96px; font-size: 19px; border-radius: 20px; }
  #mic.listening { background: #7c2d2d; border-color: #e05d5d; }
  #heard { font-size: 19px; margin: 10px 0 0; min-height: 26px; color: #cfe0ef; }
  #answer { color: #6ee7a8; margin: 6px 0 0; min-height: 22px; font-size: 16px; }
  .plan { margin-top: 10px; }
  .plan ol { margin: 8px 0 0; padding-left: 22px; color: #b9c9d8; font-size: 15px; }
  .plan li { margin: 4px 0; }
  .actions { display: flex; gap: 10px; margin-top: 12px; flex-wrap: wrap; }
  .actions button { flex: 1 1 140px; }
  .muted { color: #7d8fa1; font-size: 14px; }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
  code { background: #0d1319; border-radius: 8px; padding: 2px 6px; font-size: 15px; }
  #urls { margin: 8px 0 0; padding-left: 18px; font-size: 14px; color: #b9c9d8; }
  #urls li { margin: 4px 0; word-break: break-all; }
  .hidden { display: none; }
</style>
</head>
<body>
<h1>Archicad · рабочее место в комнате</h1>
<div class="sub" id="server">телефон подключается…</div>

<div class="card">
  <div class="row">
    <div><span class="dot" id="archicadDot"></span> <span id="archicadText">Archicad</span></div>
    <div><span class="dot" id="tvDot"></span> <span id="tvText">телевизор</span></div>
  </div>
  <button id="mic">Нажмите и говорите</button>
  <p id="heard"></p>
  <p id="answer"></p>
  <div class="plan hidden" id="plan">
    <div class="muted" id="planName"></div>
    <ol id="steps"></ol>
    <div class="actions">
      <button class="primary" id="run">Выполнить</button>
      <button id="cancel">Отмена</button>
    </div>
  </div>
</div>

<div class="card">
  <div class="muted">Телевизор</div>
  <div class="actions">
    <button id="tvStart">Показать поток</button>
    <button id="tvProject">Miracast</button>
    <button id="tvStop" class="danger">Остановить</button>
  </div>
  <ul id="urls"></ul>
  <div class="muted" id="tvNote"></div>
</div>

<div class="card">
  <div class="muted">Компьютер и мост</div>
  <div id="bridge" style="margin-top:6px"></div>
  <button id="refresh" style="margin-top:10px">Проверить связь</button>
</div>

<script>
const $ = (id) => document.getElementById(id);
let plan = null;
let recognition = null;
let listening = false;

function setState(id, on, text, okText, badText) {
  const dot = $(id + "Dot"), label = $(id + "Text");
  dot.className = "dot " + (on ? "on" : "off");
  label.textContent = on ? okText : badText;
}

async function get(url) {
  const response = await fetch(url, {cache: "no-store"});
  if (!response.ok) { throw new Error("HTTP " + response.status); }
  return response.json();
}

async function post(url, body) {
  const response = await fetch(url, {method: "POST", headers: {"Content-Type": "application/json"},
                                    body: JSON.stringify(body || {})});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) { throw new Error(data.error || ("HTTP " + response.status)); }
  return data;
}

async function refresh() {
  try {
    const state = await get("/mobile/state");
    $("server").textContent = "Компьютер: " + location.host + "  ·  мост " +
      (state.server.continuous ? "слушает без рук" : "ждёт кнопку");
    setState("archicad", state.archicad.running, null,
             state.archicad.running ? "Archicad открыт" : "Archicad не запущен",
             "Archicad не запущен");
    setState("tv", !!state.tv.stream, null,
             state.tv.stream ? "поток идёт" : "телевизор свободен", "телевизор свободен");
    $("bridge").innerHTML = "Мост: <code>" + (state.server.bridge || "—") + "</code>" +
      " · страниц: " + state.server.clients;
    $("urls").innerHTML = (state.tv.urls || []).map((url) => "<li>" + url + "</li>").join("");
  } catch (error) {
    $("server").textContent = "Нет связи с компьютером: " + error.message;
    setState("archicad", false, null, "", "нет связи");
    setState("tv", false, null, "", "нет связи");
  }
}

function showPlan(data) {
  plan = data.plan;
  $("heard").textContent = "Вы: " + data.text;
  $("answer").textContent = data.spoken || "";
  $("planName").textContent = (plan.path || "") + " · " + (plan.name || "");
  $("steps").innerHTML = (plan.steps || []).map((step) => {
    const text = step.tool || step.command || step.script || step.menu_action || step.ask ||
                 step.desktop || JSON.stringify(step);
    return "<li>" + text + "</li>";
  }).join("") || "<li>" + ((plan.needsInput || []).join("; ") || "шагов нет") + "</li>";
  $("plan").classList.remove("hidden");
  $("mic").textContent = "Нажмите и говорите";
  if (window.NativeTts && data.spoken) { window.NativeTts.speak(data.spoken); }
  else if (window.speechSynthesis && data.spoken) {
    const utterance = new SpeechSynthesisUtterance(data.spoken);
    utterance.lang = "ru-RU";
    window.speechSynthesis.speak(utterance);
  }
}

async function send(text) {
  $("heard").textContent = "Вы: " + text;
  $("answer").textContent = "думаю…";
  try {
    showPlan(await post("/mobile/voice", {text: text}));
  } catch (error) {
    $("answer").textContent = "Не получилось: " + error.message;
  }
}

function listen() {
  if (listening) { stopListening(); return; }
  if (window.NativeSpeech) { window.NativeSpeech.start(); return; }
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Recognition) {
    $("heard").textContent = "Этот браузер не распознаёт речь: откройте приложение или Chrome.";
    return;
  }
  recognition = new Recognition();
  recognition.lang = "ru-RU";
  recognition.interimResults = false;
  recognition.maxAlternatives = 1;
  recognition.onstart = () => { listening = true; $("mic").classList.add("listening");
                                $("mic").textContent = "Слушаю…"; };
  recognition.onresult = (event) => {
    const text = event.results[0][0].transcript.trim();
    stopListening();
    if (text) { send(text); }
  };
  recognition.onerror = (event) => { stopListening();
                                     $("answer").textContent = "Не расслышал: " + event.error; };
  recognition.onend = () => stopListening();
  try { recognition.start(); } catch (error) { $("answer").textContent = String(error); }
}

function stopListening() {
  listening = false;
  $("mic").classList.remove("listening");
  $("mic").textContent = "Нажмите и говорите";
  if (recognition) { try { recognition.stop(); } catch (error) { /* already stopped */ } }
}

/* The Android app reports its own microphone here. */
window.onNativeSpeech = function (text) { stopListening(); if (text) { send(text); } };
window.onNativeSpeechState = function (active) {
  listening = !!active;
  $("mic").classList.toggle("listening", listening);
  $("mic").textContent = listening ? "Слушаю…" : "Нажмите и говорите";
};

$("mic").addEventListener("click", listen);
$("cancel").addEventListener("click", () => { $("plan").classList.add("hidden"); plan = null; });
$("run").addEventListener("click", async () => {
  if (!plan) { return; }
  $("run").disabled = true;
  try {
    const answer = await post("/mobile/run", {steps: plan.steps, confirm: true});
    $("answer").textContent = "Готово: шагов " + answer.steps + ".";
    $("plan").classList.add("hidden");
    plan = null;
  } catch (error) {
    $("answer").textContent = "Не выполнено: " + error.message;
  } finally { $("run").disabled = false; }
});

async function tv(action, note) {
  try {
    const answer = await post("/mobile/tv", {action: action});
    $("tvNote").textContent = note || JSON.stringify(answer.stream || answer.display || answer);
    refresh();
  } catch (error) { $("tvNote").textContent = error.message; }
}
$("tvStart").addEventListener("click", () => tv("start", "Поток запущен: откройте адрес на телевизоре."));
$("tvProject").addEventListener("click", () => tv("project", "Выберите телевизор в панели Windows."));
$("tvStop").addEventListener("click", () => tv("stop", "Поток остановлен."));
$("refresh").addEventListener("click", refresh);

refresh();
</script>
</body>
</html>
"""
