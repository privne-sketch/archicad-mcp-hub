"""The phone in the room: a microphone, a chat with the agent, and the TV behind it.

The desk can be far away - Archicad, the MCP server and the AI client may run on a machine in
another country, behind a static address. The phone does not care: it opens the bridge's page,
and the page does the whole job.

1. **Setup is one address.** The phone is told where the bridge lives (``https://…`` or
   ``http://<ip>:8766``) once; ``/health`` proves it, and the address is remembered.
2. **The TV is found from the room.** SSDP from the phone finds the MediaRenderer on the local
   Wi-Fi; the page to open on it is built from the address the phone itself used, so it works
   through the internet as well as on a LAN.
3. **Voice and chat are the same conversation.** The microphone and the text box both end in the
   chat; a phrase goes to ``/mobile/chat`` when an agent is listening (``archicad_voice_task``
   in a loop) and to ``/mobile/voice`` otherwise, where the project's own router turns it into a
   plan the phone can confirm.
4. **The agent answers aloud.** ``archicad_voice_say`` publishes a ``speak`` event: the phone puts
   the sentence in the chat and speaks it with the voice chosen in the settings.
5. **The TV shows the workspace.** ``/mobile/tv`` starts the MJPEG stream the TV's browser opens,
   or the Windows wireless-display panel when the computer is in the same room.

The page in :data:`PAGE` is the whole client: it opens in any browser and inside the Android app's
WebView, where :class:`~archicad_mcp_hub.mobile.NativeSpeech` (the app's JavaScript interface)
replaces the browser's speech recognition with the phone's own.
"""

from __future__ import annotations

import base64
import os
import time
from pathlib import Path
from typing import Any

from . import tv as tv_module


class MobileError(RuntimeError):
    """The phone asked for something the bridge cannot do."""


VERSION = "2.0"
FONTS = Path(__file__).resolve().parent / "data" / "fonts"


# --------------------------------------------------------------------------- #
# What the phone asks for
# --------------------------------------------------------------------------- #
def split_host(value: str) -> tuple[str, int | None]:
    """``example.com:8766`` → ``("example.com", 8766)``; brackets keep IPv6 whole."""
    text = (value or "").strip()
    if not text:
        return "", None
    if text.startswith("["):
        host, _, rest = text[1:].partition("]")
        port = rest.lstrip(":")
        return host, int(port) if port.isdigit() else None
    if text.count(":") == 1:
        host, _, port = text.partition(":")
        if port.isdigit():
            return host, int(port)
    return text, None


def state(bridge, host: str = "", scheme: str = "") -> dict[str, Any]:
    """Everything the phone's first screen needs, in one call.

    ``host`` is the address the phone used (the HTTP ``Host`` header): the URLs for the TV are
    built from it, so a bridge behind a static address hands out addresses that work from the
    room, not from the server's own network.
    """
    stream = bridge.stream() if bridge is not None else None
    address, header_port = split_host(host)
    port = header_port or int(os.environ.get("ARCHICAD_MCP_VOICE_PORT", "8766"))
    scheme = scheme or "http"
    addresses = [address] if address else tv_module.lan_addresses()
    return {
        "server": {"bridge": _bridge_url(bridge, addresses, port),
                   "host": host or None,
                   "clients": bridge.clients() if bridge is not None else 0,
                   "continuous": bool(getattr(bridge, "_continuous", False)),
                   "version": VERSION},
        "archicad": _archicad(),
        "agent": {"listening": agent_listening(bridge),
                  "secondsAgo": _seconds_since(getattr(bridge, "_last_poll", 0.0))},
        "tv": {"stream": stream.status() if stream is not None else None,
               "urls": [tv_module.bridge_url(item, port, "/tv", scheme)
                        for item in addresses]},
        "mobile": {"page": "/mobile", "chat": "/mobile/chat", "discovery": "/mobile/discovery"},
    }


def _bridge_url(bridge, addresses: list[str], port: int) -> str | None:
    """The bridge as a phone can reach it: a bound ``0.0.0.0`` is not an address."""
    if bridge is None:
        return None
    if bridge.host not in ("0.0.0.0", "", "::"):
        return bridge.url
    return tv_module.bridge_url(addresses[0], port, "/mobile") if addresses else bridge.url


def bridge_url(bridge, addresses: list[str] | None = None,
               port: int | None = None) -> str | None:
    """The bridge as a phone can reach it (kept for callers that pass no ``Host``)."""
    port = int(port or os.environ.get("ARCHICAD_MCP_VOICE_PORT", "8766"))
    addresses = tv_module.lan_addresses() if addresses is None else addresses
    return _bridge_url(bridge, addresses, port)


def agent_listening(bridge) -> bool:
    """Is an agent polling the bridge for phrases right now?"""
    if bridge is None:
        return False
    return _since(getattr(bridge, "_last_poll", 0.0)) <= 30.0


def _seconds_since(stamp: float) -> float | None:
    return round(max(0.0, time.time() - stamp), 1) if stamp else None


def _since(stamp: float) -> float:
    return _seconds_since(stamp) or 1e9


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


def discovery(arp_text: str = "", mac: str = "", host: str = "",
              scheme: str = "") -> dict[str, Any]:
    """The TV as the room sees it, and the page to open on it.

    The address comes from the phone's own request when the bridge is far away, and from the
    computer's ARP table when it is in the same room: the two sources fail differently.
    """
    from . import server

    address, header_port = split_host(host)
    port = header_port or int(os.environ.get("ARCHICAD_MCP_VOICE_PORT", "8766"))
    scheme = scheme or "http"
    wanted = mac or os.environ.get(tv_module.TV_MAC_ENV, "")
    found = tv_module.find_tv(arp_text or server._arp_table(), wanted)
    addresses = [address] if address else tv_module.lan_addresses()
    return {
        "tv": found["tv"],
        "candidates": found["candidates"][:5],
        "mac": wanted or None,
        "urls": [tv_module.bridge_url(item, port, "/tv", scheme) for item in addresses],
        "mobileUrls": [tv_module.bridge_url(item, port, "/mobile", scheme)
                       for item in addresses],
        "note": found["note"],
        "hint": ("Откройте на телевизоре адрес из urls (или включите Miracast, если компьютер "
                 "в той же комнате): там будет рабочее место Archicad."),
    }


def chat(bridge, text: str, client: str = "") -> dict[str, Any]:
    """A message for the agent: it lands in the same queue the agent listens to.

    The phrase is also published to every open page as a ``chat`` event, so the television and
    the other phones show the conversation too.
    """
    phrase = (text or "").strip()
    if not phrase:
        raise MobileError("Сообщение пустое: телефон не услышал слов.")
    bridge.push_transcript(phrase)
    bridge.publish_chat("user", phrase, client)
    listening = agent_listening(bridge)
    return {"ok": True, "text": phrase, "queued": True, "agent": listening,
            "note": (None if listening else
                     "Агент сейчас не слушает: запустите archicad_voice_task, чтобы он ответил.")}


def voice(text: str) -> dict[str, Any]:
    """Route one spoken phrase with the project's router, without an agent in the loop."""
    phrase = (text or "").strip()
    if not phrase:
        raise MobileError("Фраза пустая: телефон не услышал слов.")
    from . import server

    plan = server._route(phrase)
    return {"text": phrase, "plan": plan, "spoken": spoken(plan), "agent": None}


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
    if path == "script":
        return f"Для этого есть готовый сценарий {name}. Запустить?"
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
                "urls": [tv_module.tv_url(address, port)
                         for address in tv_module.lan_addresses()]}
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
def _font(name: str) -> str:
    """A subsetted woff2 as a data URI, so the page needs no network for its typeface."""
    data = (FONTS / name).read_bytes()
    return "data:font/woff2;base64," + base64.b64encode(data).decode("ascii")


def page() -> str:
    """The phone's page with its two typefaces embedded."""
    return (PAGE.replace("__PLAY_REGULAR__", _font("play-regular.woff2"))
            .replace("__PLAY_BOLD__", _font("play-bold.woff2")))


PAGE = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#07080a">
<title>Archicad · агент</title>
<style>
  @font-face { font-family: "Play"; font-weight: 400; font-style: normal;
               src: url(__PLAY_REGULAR__) format("woff2"); }
  @font-face { font-family: "Play"; font-weight: 700; font-style: normal;
               src: url(__PLAY_BOLD__) format("woff2"); }
  :root {
    --bg: #07080a; --panel: #0d0f13; --panel-2: #12151b; --line: #1f242d;
    --gold: #d4af37; --gold-2: #f0d78c; --gold-dim: rgba(212, 175, 55, .26);
    --text: #e9e6df; --muted: #8b8f98; --ok: #6ee7a8; --bad: #e06060;
    --font: "Play", "Segoe UI", Roboto, system-ui, sans-serif;
    --mono: "JetBrains Mono", "SF Mono", "Roboto Mono", ui-monospace, monospace;
    color-scheme: dark;
  }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  html, body { height: 100%; }
  body {
    margin: 0; display: flex; flex-direction: column;
    background:
      repeating-linear-gradient(0deg, rgba(255, 255, 255, .012) 0 1px, transparent 1px 3px),
      radial-gradient(120% 55% at 50% 0%, rgba(212, 175, 55, .13), transparent 62%),
      var(--bg);
    color: var(--text); font: 16px/1.5 var(--font);
    padding: calc(10px + env(safe-area-inset-top)) 14px
             calc(10px + env(safe-area-inset-bottom));
  }
  header { display: flex; align-items: center; justify-content: space-between;
           padding-bottom: 10px; border-bottom: 1px solid var(--gold-dim); }
  .brand { font-weight: 700; font-size: 17px; letter-spacing: .22em; text-transform: uppercase; }
  .brand .mark { display: inline-block; width: 26px; height: 26px; line-height: 24px;
                 text-align: center; border: 1px solid var(--gold); color: var(--gold);
                 border-radius: 6px; margin-right: 10px; letter-spacing: 0; }
  .brand .thin { color: var(--gold); }
  .gear { background: none; border: 1px solid var(--gold-dim); color: var(--gold);
          font: 600 11px/1 var(--mono); letter-spacing: .16em; text-transform: uppercase;
          padding: 9px 12px; border-radius: 999px; cursor: pointer; }
  .chips { display: flex; gap: 6px; padding: 9px 0 7px; overflow-x: auto;
           scrollbar-width: none; }
  .chips::-webkit-scrollbar { display: none; }
  .chip { flex: 0 0 auto; }
  .chip { display: inline-flex; align-items: center; gap: 6px; padding: 5px 9px;
          border: 1px solid var(--line); border-radius: 999px; color: var(--muted);
          font: 500 9px/1 var(--mono); letter-spacing: .12em; text-transform: uppercase; }
  .chip i { width: 6px; height: 6px; border-radius: 50%; background: #3a4048; }
  .chip.on { color: var(--text); border-color: var(--gold-dim); }
  .chip.on i { background: var(--gold); box-shadow: 0 0 8px var(--gold-dim); }
  .chip.bad i { background: var(--bad); }

  main { flex: 1; overflow-y: auto; padding: 6px 2px 12px; scroll-behavior: smooth; }
  main::-webkit-scrollbar { width: 4px; }
  main::-webkit-scrollbar-thumb { background: var(--gold-dim); border-radius: 2px; }
  .day { text-align: center; color: #5c6169; font: 500 10px/1 var(--mono);
         letter-spacing: .18em; text-transform: uppercase; margin: 14px 0 10px; }
  .msg { max-width: 86%; margin: 0 0 10px; padding: 10px 13px; border-radius: 14px;
         font-size: 15.5px; line-height: 1.45; animation: rise .18s ease-out; }
  @keyframes rise { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; } }
  .msg .who { display: block; margin-bottom: 4px; color: var(--gold);
              font: 700 9px/1 var(--mono); letter-spacing: .18em; text-transform: uppercase; }
  .msg.user { margin-left: auto; background: linear-gradient(180deg, #1b1710, #131109);
              border: 1px solid rgba(212, 175, 55, .38); border-bottom-right-radius: 4px; }
  .msg.agent { margin-right: auto; background: var(--panel);
               border: 1px solid var(--line); border-bottom-left-radius: 4px; }
  .msg.system { margin: 0 auto 12px; max-width: 92%; text-align: center; background: none;
                border: 1px dashed var(--line); color: var(--muted); font-size: 13px;
                border-radius: 10px; }
  .msg.error { border-color: rgba(224, 96, 96, .5); color: #f3b7b7; }
  .msg .meta { display: block; margin-top: 6px; color: #6c7078;
               font: 500 9px/1 var(--mono); letter-spacing: .12em; text-transform: uppercase; }
  .plan { margin: 2px 0 12px; padding: 12px; border: 1px solid var(--gold-dim);
          border-radius: 14px; background: rgba(212, 175, 55, .04); }
  .plan h4 { margin: 0 0 8px; font: 700 11px/1 var(--mono); letter-spacing: .16em;
             text-transform: uppercase; color: var(--gold); }
  .plan ol { margin: 0; padding-left: 20px; color: #cfd3d9; font-size: 14px; }
  .plan li { margin: 3px 0; }
  .plan .row { display: flex; gap: 8px; margin-top: 10px; }
  .plan button { flex: 1; }
  .qreply { display: flex; gap: 8px; margin-top: 8px; }
  .qreply input { flex: 1; }

  .composer { display: flex; align-items: center; gap: 8px; padding-top: 9px;
              border-top: 1px solid var(--gold-dim); }
  .composer input { flex: 1; background: var(--panel); border: 1px solid var(--line);
                    color: var(--text); border-radius: 999px; padding: 12px 16px;
                    font: 15.5px/1.3 var(--font); outline: none; }
  .composer input:focus { border-color: var(--gold); box-shadow: 0 0 0 3px rgba(212,175,55,.12); }
  .round { width: 46px; height: 46px; border-radius: 50%; border: 1px solid var(--gold-dim);
           background: var(--panel); color: var(--gold); font-size: 17px; cursor: pointer;
           display: grid; place-items: center; transition: transform .08s ease; }
  .round:active { transform: scale(.94); }
  #mic { border-color: var(--gold); }
  #mic.listening { background: var(--gold); color: #0b0a06;
                   box-shadow: 0 0 0 6px rgba(212, 175, 55, .14); animation: pulse 1.2s infinite; }
  @keyframes pulse { 50% { box-shadow: 0 0 0 11px rgba(212, 175, 55, .05); } }
  button, .btn { font: 600 12px/1 var(--font); letter-spacing: .06em; color: var(--text);
                 background: var(--panel-2); border: 1px solid var(--line); border-radius: 10px;
                 padding: 11px 14px; cursor: pointer; }
  .btn.gold { color: #14110a; background: linear-gradient(180deg, var(--gold-2), var(--gold));
              border-color: var(--gold); }
  .btn.ghost { background: none; color: var(--muted); }
  .btn.danger { color: #f3b7b7; border-color: rgba(224, 96, 96, .45); }

  .sheet { position: fixed; inset: 0; background: rgba(4, 5, 7, .72); backdrop-filter: blur(6px);
           display: flex; align-items: flex-end; z-index: 20; }
  .sheet.hidden { display: none; }
  .sheet .card { width: 100%; max-height: 82vh; overflow-y: auto; background: var(--panel);
                 border-top: 1px solid var(--gold-dim); border-radius: 18px 18px 0 0;
                 padding: 18px 16px calc(18px + env(safe-area-inset-bottom)); }
  .sheet h3 { margin: 0 0 4px; font: 700 12px/1 var(--mono); letter-spacing: .18em;
              text-transform: uppercase; color: var(--gold); }
  .sheet p { margin: 6px 0 14px; color: var(--muted); font-size: 13px; }
  .field { margin: 0 0 14px; }
  .field label { display: block; margin-bottom: 6px; color: var(--muted);
                 font: 600 10px/1 var(--mono); letter-spacing: .14em; text-transform: uppercase; }
  .field select, .field input { width: 100%; background: var(--panel-2);
                                border: 1px solid var(--line); color: var(--text);
                                border-radius: 10px; padding: 11px 12px; font: 14px/1.3 var(--font); }
  .row { display: flex; gap: 8px; flex-wrap: wrap; }
  .row .btn { flex: 1 1 130px; }
  .urls { margin: 8px 0 0; padding-left: 16px; color: #b9c0c8; font: 12px/1.5 var(--mono); }
  .urls li { margin: 4px 0; word-break: break-all; }
  .hint { color: #6c7078; font-size: 12px; }
</style>
</head>
<body>
<header>
  <div class="brand"><span class="mark">A</span>Archicad <span class="thin">Hub</span></div>
  <button class="gear" id="gear">настройки</button>
</header>
<div class="chips">
  <span class="chip" id="chipServer"><i></i>мост</span>
  <span class="chip" id="chipAgent"><i></i>агент</span>
  <span class="chip" id="chipArchicad"><i></i>Archicad</span>
  <span class="chip" id="chipTv"><i></i>ТВ</span>
</div>
<main id="chat"></main>
<div class="composer">
  <input id="text" autocomplete="off" placeholder="Напишите агенту…">
  <button class="round" id="mic" title="Сказать">●</button>
  <button class="round" id="send" title="Отправить">→</button>
</div>

<section class="sheet hidden" id="sheet">
  <div class="card">
    <h3>Настройки</h3>
    <p id="serverLine">—</p>
    <div class="field">
      <label for="voice">Голос ответов</label>
      <select id="voice"><option>загружаю…</option></select>
    </div>
    <div class="field">
      <label>Телевизор</label>
      <div class="row">
        <button class="btn gold" id="tvStart">Показать поток</button>
        <button class="btn" id="tvProject">Miracast</button>
        <button class="btn danger" id="tvStop">Остановить</button>
      </div>
      <ul class="urls" id="urls"></ul>
      <div class="hint" id="tvNote"></div>
    </div>
    <div class="row">
      <button class="btn ghost" id="refresh">Проверить связь</button>
      <button class="btn ghost" id="close">Закрыть</button>
    </div>
  </div>
</section>

<script>
const $ = (id) => document.getElementById(id);
const MY_ID = Math.random().toString(36).slice(2, 10);
const chatBox = $("chat");
let stateCache = {agent: {listening: false}, tv: {urls: []}};
let pendingId = null;
let listening = false;
let recognition = null;
let voices = [];
let voiceName = localStorage.getItem("archicad.voice") || "";

/* ---------------------------------------------------------------- messages */
function addMessage(role, text, extra) {
  const node = document.createElement("div");
  node.className = "msg " + role;
  const who = role === "user" ? "Вы" : role === "agent" ? "Агент" : "";
  node.innerHTML = (who ? '<span class="who">' + who + "</span>" : "") +
                   "<span>" + String(text == null ? "" : text).replace(/[&<>]/g, (c) => (
                     {"&": "&amp;", "<": "&lt;", ">": "&gt;"}[c])) + "</span>" +
                   (extra ? '<span class="meta">' + extra + "</span>" : "");
  chatBox.appendChild(node);
  chatBox.scrollTop = chatBox.scrollHeight;
  return node;
}

function addSystem(text) { return addMessage("system", text); }

function renderPlan(data) {
  const plan = data.plan || {};
  const card = document.createElement("div");
  card.className = "plan";
  const steps = (plan.steps || []).map((step) => {
    const text = step.tool || step.command || step.script || step.menu_action || step.ask ||
                 step.desktop || JSON.stringify(step);
    return "<li>" + String(text).replace(/[&<>]/g, (c) => (
      {"&": "&amp;", "<": "&lt;", ">": "&gt;"}[c])) + "</li>";
  }).join("");
  card.innerHTML = "<h4>" + (plan.path || "план") + " · " + (plan.name || "") + "</h4>" +
                   (steps ? "<ol>" + steps + "</ol>" : "") +
                   '<div class="row"><button class="btn gold" data-run>Выполнить</button>' +
                   '<button class="btn ghost" data-cancel>Отмена</button></div>';
  chatBox.appendChild(card);
  chatBox.scrollTop = chatBox.scrollHeight;
  card.querySelector("[data-cancel]").onclick = () => card.remove();
  card.querySelector("[data-run]").onclick = async () => {
    card.querySelector("[data-run]").disabled = true;
    try {
      const answer = await post("/mobile/run", {steps: plan.steps, confirm: true});
      card.remove();
      addMessage("agent", "Готово: шагов " + answer.steps + ".");
    } catch (error) { addMessage("system", "Не выполнено: " + error.message); }
  };
}

function addQuestion(message) {
  const node = addMessage("agent", message.text, "вопрос");
  const row = document.createElement("div");
  row.className = "qreply";
  row.innerHTML = '<input placeholder="Ответ…"><button class="btn gold">Ответить</button>';
  node.appendChild(row);
  const input = row.querySelector("input");
  const reply = async () => {
    const text = input.value.trim();
    if (!text) return;
    await post("/result", {id: message.id, text: text});
    addMessage("user", text);
    row.remove();
  };
  row.querySelector("button").onclick = reply;
  input.onkeydown = (event) => { if (event.key === "Enter") reply(); };
  speak(message.text);
}

/* -------------------------------------------------------------------- http */
async function get(url) {
  const response = await fetch(url, {cache: "no-store"});
  if (!response.ok) throw new Error("HTTP " + response.status);
  return response.json();
}

async function post(url, body) {
  const response = await fetch(url, {method: "POST", headers: {"Content-Type": "application/json"},
                                    body: JSON.stringify(body || {})});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || ("HTTP " + response.status));
  return data;
}

/* ------------------------------------------------------------------ status */
function chip(id, on, text, title) {
  const node = $(id);
  node.classList.toggle("on", !!on);
  node.classList.toggle("bad", on === false);
  node.lastChild.textContent = text;
  node.title = title || text;
}

async function refresh() {
  try {
    const state = await get("/mobile/state");
    stateCache = state;
    chip("chipServer", true, "мост", state.server.host || "мост");
    chip("chipAgent", state.agent.listening,
         state.agent.listening ? "агент слушает" : "агент",
         state.agent.listening ? "Агент на связи: фразы уходят ему" : "Агент не слушает: фраза идёт маршрутизатору");
    chip("chipArchicad", state.archicad.running, "Archicad",
         state.archicad.running ? "Archicad открыт" : "Archicad не запущен");
    chip("chipTv", !!state.tv.stream, "ТВ", state.tv.stream ? "Поток на телевизор идёт" : "Поток остановлен");
    $("serverLine").textContent = "Компьютер: " + (state.server.bridge || location.host) +
      " · страниц: " + state.server.clients;
    $("urls").innerHTML = (state.tv.urls || []).map((url) => "<li>" + url + "</li>").join("");
  } catch (error) {
    chip("chipServer", false, "нет связи", "Мост не отвечает");
    addSystem("Нет связи с компьютером: " + error.message);
  }
}

/* ------------------------------------------------------------------- voice */
function loadVoices() {
  if (window.NativeTts) {
    const list = JSON.parse(window.NativeTts.voices() || "[]");
    voices = list.map((item) => ({name: item.name, lang: item.locale || item.lang}));
  } else if (window.speechSynthesis) {
    voices = window.speechSynthesis.getVoices().map((item) => (
      {name: item.name, lang: item.lang, voice: item}));
  }
  drawVoices();
}

function drawVoices() {
  const select = $("voice");
  const ru = voices.filter((item) => /^ru/i.test(item.lang || ""));
  const list = (ru.length ? ru : voices).slice(0, 24);
  select.innerHTML = list.length
    ? list.map((item) => '<option value="' + item.name + '">' + item.name + "</option>").join("")
    : "<option>голосов нет</option>";
  if (voiceName) select.value = voiceName;
  if (!voiceName && list.length) { voiceName = list[0].name; select.value = voiceName; }
  select.onchange = () => {
    voiceName = select.value;
    localStorage.setItem("archicad.voice", voiceName);
    if (window.NativeTts) window.NativeTts.setVoice(voiceName);
    speak("Это голос для ответов агента.");
  };
}

function speak(text) {
  if (!text || !window.speechSynthesis) return;
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.lang = "ru-RU";
  utterance.rate = 1.02;
  const chosen = voices.find((item) => item.name === voiceName);
  if (chosen && chosen.voice) utterance.voice = chosen.voice;
  window.speechSynthesis.cancel();
  window.speechSynthesis.speak(utterance);
}

/* --------------------------------------------------------------------- mic */
function startMicrophone(forAgent) {
  if (window.NativeSpeech) {
    pendingId = forAgent || null;
    window.NativeSpeech.start();
    return;
  }
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Recognition) { addSystem("Этот браузер не распознаёт речь: откройте приложение или Chrome."); return; }
  recognition = recognition || new Recognition();
  recognition.lang = "ru-RU";
  recognition.interimResults = false;
  recognition.maxAlternatives = 1;
  recognition.onstart = () => setListening(true);
  recognition.onresult = (event) => {
    const text = event.results[0][0].transcript.trim();
    setListening(false);
    if (forAgent) post("/result", {id: forAgent, text: text});
    else if (text) send(text);
  };
  recognition.onerror = () => { setListening(false); };
  recognition.onend = () => setListening(false);
  try { recognition.start(); } catch (error) { addSystem(String(error)); }
}

function setListening(on) {
  listening = !!on;
  $("mic").classList.toggle("listening", listening);
  $("mic").textContent = listening ? "■" : "●";
}

/* The Android app reports its own microphone here. */
window.onNativeSpeech = function (text) {
  setListening(false);
  if (pendingId) { post("/result", {id: pendingId, text: text}); pendingId = null; return; }
  if (text) send(text);
};
window.onNativeSpeechState = function (active) { setListening(!!active); };

/* -------------------------------------------------------------------- chat */
async function send(text) {
  const phrase = String(text || "").trim();
  if (!phrase) return;
  addMessage("user", phrase);
  $("text").value = "";
  const agent = stateCache.agent && stateCache.agent.listening;
  try {
    if (agent) {
      await post("/mobile/chat", {text: phrase, client: MY_ID});
    } else {
      const data = await post("/mobile/voice", {text: phrase});
      renderPlan(data);
      speak(data.spoken);
    }
  } catch (error) {
    addMessage("system", "Не получилось: " + error.message);
  }
}

/* ------------------------------------------------------------------ events */
const events = new EventSource("/events");
events.onopen = () => refresh();
events.onerror = () => chip("chipServer", false, "нет связи");
events.onmessage = (event) => {
  const message = JSON.parse(event.data);
  if (message.type === "chat") {
    if (message.from !== MY_ID) addMessage(message.role, message.text);
  } else if (message.type === "transcript") {
    if (message.from !== MY_ID) addMessage("user", message.text);
  } else if (message.type === "speak") {
    addMessage("agent", message.text);
    speak(message.text);
  } else if (message.type === "ask") {
    addQuestion(message);
  } else if (message.type === "listen") {
    startMicrophone(message.id);
  } else if (message.type === "tv") {
    refresh();
  }
};

/* ------------------------------------------------------------------- wires */
$("send").onclick = () => send($("text").value);
$("text").onkeydown = (event) => { if (event.key === "Enter") send($("text").value); };
$("mic").onclick = () => { if (listening) { setListening(false); } else { startMicrophone(null); } };
$("gear").onclick = () => { $("sheet").classList.remove("hidden"); loadVoices(); };
$("close").onclick = () => $("sheet").classList.add("hidden");
$("refresh").onclick = refresh;
async function tv(action, note) {
  try {
    const answer = await post("/mobile/tv", {action: action});
    $("tvNote").textContent = note || JSON.stringify(answer.stream || answer.display || answer);
    refresh();
  } catch (error) { $("tvNote").textContent = error.message; }
}
$("tvStart").onclick = () => tv("start", "Поток запущен: откройте адрес на телевизоре.");
$("tvProject").onclick = () => tv("project", "Выберите телевизор в панели Windows.");
$("tvStop").onclick = () => tv("stop", "Поток остановлен.");

loadVoices();
if (window.speechSynthesis) window.speechSynthesis.onvoiceschanged = loadVoices;
refresh();
addSystem("Говорите или пишите — фраза уйдёт агенту, ответ появится здесь и прозвучит.");
setInterval(refresh, 10000);
</script>
</body>
</html>
"""
