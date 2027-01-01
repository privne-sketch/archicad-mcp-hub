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
  .chip { flex: 0 0 auto; display: inline-flex; align-items: center; gap: 6px; padding: 5px 9px;
          border: 1px solid var(--line); border-radius: 999px; color: var(--muted);
          font: 500 9px/1 var(--mono); letter-spacing: .12em; text-transform: uppercase; }
  .chip i { width: 6px; height: 6px; border-radius: 50%; background: #3a4048; }
  .chip.on { color: var(--text); border-color: var(--gold-dim); }
  .chip.on i { background: var(--gold); box-shadow: 0 0 8px var(--gold-dim); }
  .chip.bad i { background: var(--bad); }

  main { flex: 1; overflow-y: auto; padding: 6px 2px 12px; scroll-behavior: smooth; }
  main::-webkit-scrollbar { width: 4px; }
  main::-webkit-scrollbar-thumb { background: var(--gold-dim); border-radius: 2px; }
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

  .modes { display: flex; gap: 6px; padding: 8px 0 7px; }
  .mode { flex: 1; display: inline-flex; align-items: center; justify-content: center; gap: 8px;
          padding: 9px 10px; border: 1px solid var(--line); border-radius: 999px;
          background: none; color: var(--muted); font: 600 11px/1 var(--font);
          letter-spacing: .12em; text-transform: uppercase; cursor: pointer; }
  .mode.on { color: #14110a; background: linear-gradient(180deg, var(--gold-2), var(--gold));
             border-color: var(--gold); }
  .mode .dot { width: 6px; height: 6px; border-radius: 50%; background: currentColor; opacity: .7; }

  .composer { display: flex; align-items: center; gap: 8px; padding-top: 9px;
              border-top: 1px solid var(--gold-dim); }
  .composer input { flex: 1; background: var(--panel); border: 1px solid var(--line);
                    color: var(--text); border-radius: 999px; padding: 12px 16px;
                    font: 15.5px/1.3 var(--font); outline: none; min-width: 0; }
  .composer input:focus { border-color: var(--gold); box-shadow: 0 0 0 3px rgba(212,175,55,.12); }
  .composer input:disabled { color: #6c7078; background: #0a0c0f; }
  .round { width: 46px; height: 46px; flex: 0 0 46px; border-radius: 50%;
           border: 1px solid var(--gold-dim); background: var(--panel); color: var(--gold);
           font-size: 17px; cursor: pointer; display: grid; place-items: center;
           transition: transform .08s ease; }
  .round:active { transform: scale(.94); }
  .round[hidden] { display: none; }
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

  /* ------------------------------------------------------------ the door */
  .gate { position: fixed; inset: 0; z-index: 40; display: flex; align-items: center;
          justify-content: center; padding: 24px;
          background: radial-gradient(90% 60% at 50% 20%, rgba(212, 175, 55, .12), transparent 70%),
                      rgba(5, 6, 8, .97); }
  .gate.hidden { display: none; }
  .gate .card { width: 100%; max-width: 340px; text-align: center; }
  .gate .ring { width: 66px; height: 66px; margin: 0 auto 16px; border-radius: 50%;
                border: 1px solid var(--gold); display: grid; place-items: center;
                color: var(--gold); font-size: 26px; box-shadow: 0 0 30px rgba(212,175,55,.16); }
  .gate h2 { margin: 0 0 6px; font: 700 13px/1 var(--mono); letter-spacing: .24em;
             text-transform: uppercase; color: var(--gold); }
  .gate p { margin: 0 0 18px; color: var(--muted); font-size: 13.5px; }
  .gate input { width: 100%; text-align: center; letter-spacing: .28em; font: 700 20px/1 var(--mono);
                background: var(--panel); border: 1px solid var(--line); color: var(--text);
                border-radius: 12px; padding: 14px; outline: none; }
  .gate input:focus { border-color: var(--gold); }
  .gate .btn { width: 100%; margin-top: 10px; padding: 14px; }
  .gate .error { color: #f3b7b7; font-size: 13px; min-height: 18px; margin-top: 10px; }

  /* --------------------------------------------------------- the settings */
  .sheet { position: fixed; inset: 0; background: rgba(4, 5, 7, .72); backdrop-filter: blur(6px);
           display: flex; align-items: flex-end; z-index: 30; }
  .sheet.hidden { display: none; }
  .sheet .card { width: 100%; max-height: 86vh; overflow-y: auto; background: var(--panel);
                 border-top: 1px solid var(--gold-dim); border-radius: 18px 18px 0 0;
                 padding: 18px 16px calc(18px + env(safe-area-inset-bottom)); }
  .sheet h3 { margin: 0 0 4px; font: 700 12px/1 var(--mono); letter-spacing: .18em;
              text-transform: uppercase; color: var(--gold); }
  .sheet .section { margin-top: 18px; padding-top: 14px; border-top: 1px solid var(--line); }
  .sheet .section:first-of-type { border-top: none; margin-top: 12px; padding-top: 0; }
  .sheet h4 { margin: 0 0 8px; font: 700 10px/1 var(--mono); letter-spacing: .18em;
              text-transform: uppercase; color: var(--muted); }
  .sheet p { margin: 6px 0 10px; color: var(--muted); font-size: 13px; }
  .field { margin: 0 0 12px; }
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
  .input { width: 100%; box-sizing: border-box; margin-top: 8px; padding: 10px 12px; border-radius: 10px;
    border: 1px solid #2a2d33; background: #0b0c10; color: #e9e6df; font: 15px Play, sans-serif; }
  .value { color: var(--gold-2); font: 13px/1.4 var(--mono); word-break: break-all; }
  .testcard { position: fixed; inset: 0; z-index: 35; display: flex; align-items: center;
              justify-content: center; background: #05060a; }
  .testcard.hidden { display: none; }
  .testcard .card { text-align: center; padding: 28px; border: 1px solid var(--gold-dim);
                    border-radius: 18px; background: radial-gradient(circle at 50% 0%,
                    rgba(212,175,55,.16), transparent 70%), var(--panel); }
  .testcard .brand { font-size: 26px; letter-spacing: .26em; }
  .testcard .label { margin: 14px 0 6px; color: var(--gold);
                     font: 700 15px/1 var(--mono); letter-spacing: .3em; text-transform: uppercase; }
  .testcard .sub { color: var(--muted); font: 13px/1.6 var(--mono); }
  .testcard .url { color: var(--gold); font: 600 17px/1.5 var(--mono); word-break: break-all;
                   margin: 10px 0 4px; }
  .testcard .ask { color: #e9e6df; font-size: 14px; line-height: 1.6; margin-top: 6px; }
  .testcard .ok { color: #7ee0a5; font-size: 14px; line-height: 1.6; margin-top: 8px; }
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

<div class="modes">
  <button class="mode on" id="modeVoice"><span class="dot"></span>Голос</button>
  <button class="mode" id="modeType"><span class="dot"></span>Печатать</button>
</div>
<div class="composer">
  <input id="text" autocomplete="off" placeholder="Голосовой режим — скажите команду">
  <button class="round" id="mic" title="Сказать">●</button>
  <button class="round" id="send" title="Отправить" hidden>→</button>
</div>

<section class="testcard hidden" id="testcard">
  <div class="card">
    <div class="brand">Archicad <span class="thin">Hub</span></div>
    <div class="label">Тестовый сигнал</div>
    <div class="sub" id="testcardTime">—</div>
    <div class="url" id="testcardUrl">—</div>
    <div class="ask" id="testcardAsk">Откройте этот адрес в браузере телевизора —
      сам телевизор ничего не включит. Пишите целиком, вместе с <b>http://</b> и портом
      <b>8767</b>: браузер телевизора иначе ищет имя в интернете.</div>
    <div class="ok hidden" id="testcardOk">Телевизор открыл страницу: карточка уже на его
      экране.</div>
    <div class="sub hidden" id="testcardAlt"></div>
  </div>
</section>

<section class="gate hidden" id="gate">
  <div class="card">
    <div class="ring">◈</div>
    <h2>Доступ к мосту</h2>
    <p>Введите код доступа — он задан на сервере. Телефон запомнит его и больше не спросит.</p>
    <input id="code" type="password" inputmode="text" autocomplete="off" placeholder="••••••••">
    <button class="btn gold" id="unlock">Войти</button>
    <div class="error" id="gateError"></div>
  </div>
</section>

<section class="sheet hidden" id="sheet">
  <div class="card">
    <h3>Настройки</h3>
    <div class="section">
      <h4>Сервер</h4>
      <div class="value" id="serverLine">—</div>
      <p class="hint">Мост на компьютере с Archicad и агентом. Адрес вводится один раз.</p>
      <div class="row">
        <button class="btn" id="refresh">Проверить связь</button>
        <button class="btn" id="serverSettings">Сменить адрес</button>
      </div>
    </div>
    <div class="section">
      <h4>Телевизор</h4>
      <div class="row">
        <button class="btn gold" id="tvStart">Показать поток</button>
        <button class="btn" id="tvProject">Miracast</button>
        <button class="btn danger" id="tvStop">Остановить</button>
      </div>
      <ul class="urls" id="urls"></ul>
      <div class="row">
        <button class="btn" id="pair">Ссылка для телевизора</button>
        <button class="btn ghost" id="copyPair" hidden>Скопировать</button>
      </div>
      <div class="row">
        <button class="btn" id="dlnaScan">Найти телевизор</button>
        <button class="btn gold" id="dlnaPush">Отправить на телевизор</button>
      </div>
      <select id="dlnaTv" class="select hidden"></select>
      <input id="dlnaHint" class="input" type="text" inputmode="decimal" placeholder="IP телевизора, если известен — например 192.168.31.210" hidden>
      <div class="hint" id="dlnaNote"></div>
      <div class="hint" id="tvNote"></div>
    </div>
    <div class="section">
      <h4>Wi-Fi</h4>
      <p class="hint">Телефон и телевизор должны быть в одной сети, без изоляции клиентов.</p>
      <div class="row">
        <button class="btn" id="findTv">Найти телевизор</button>
        <button class="btn ghost" id="wifiSettings">Настройки Wi-Fi</button>
      </div>
      <div class="hint" id="wifiNote"></div>
    </div>
    <div class="section">
      <h4>Голос ответов</h4>
      <div class="row" id="voiceSlots"></div>
      <p class="hint" id="voiceSlotNote">—</p>
      <div class="field" id="browserVoices" hidden>
        <select id="voice"><option>загружаю…</option></select>
      </div>
      <div class="row">
        <button class="btn" id="testVoice">Проверить голос</button>
      </div>
      <p class="hint">В голосовом режиме ответы агента звучат; в режиме «Печатать» — только текст.</p>
    </div>
    <div class="section">
      <h4>Тест и эмуляция</h4>
      <p class="hint">Проверить приложение без сервера: чат, голос, план и картинка на
      телевизоре — тестовая таблица вместо рабочего стола Archicad.</p>
      <div class="row">
        <button class="btn" id="demoToggle">Демо-режим: выкл</button>
        <button class="btn ghost" id="demoTv">Тест на телевизор</button>
      </div>
      <div class="hint" id="demoNote"></div>
    </div>
    <div class="section">
      <h4>Доступ</h4>
      <div class="row">
        <button class="btn" id="relogin">Ввести код заново</button>
        <button class="btn ghost" id="logout">Выйти</button>
      </div>
    </div>
    <div class="section">
      <h4>О странице</h4>
      <p class="hint" id="about">—</p>
      <div class="row">
        <button class="btn ghost" id="close">Закрыть</button>
      </div>
    </div>
  </div>
</section>

<script>
const $ = (id) => document.getElementById(id);
const MY_ID = Math.random().toString(36).slice(2, 10);
const chatBox = $("chat");
let stateCache = {agent: {listening: false}, tv: {urls: []}};
let mode = localStorage.getItem("archicad.mode") || "voice";
let pendingId = null;
let listening = false;
let recognition = null;
let voices = [];
let voiceName = localStorage.getItem("archicad.voice") || "";
let events = null;

/* ---------------------------------------------------------------- messages */
function escapeHtml(text) {
  return String(text == null ? "" : text).replace(/[&<>]/g, (c) => (
    {"&": "&amp;", "<": "&lt;", ">": "&gt;"}[c]));
}

function addMessage(role, text, extra) {
  const node = document.createElement("div");
  node.className = "msg " + role;
  const who = role === "user" ? "Вы" : role === "agent" ? "Агент" : "";
  node.innerHTML = (who ? '<span class="who">' + who + "</span>" : "") +
                   "<span>" + escapeHtml(text) + "</span>" +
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
    return "<li>" + escapeHtml(text) + "</li>";
  }).join("");
  card.innerHTML = "<h4>" + escapeHtml(plan.path || "план") + " · " +
                   escapeHtml(plan.name || "") + "</h4>" +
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
  if (mode === "voice") {
    /* A spoken question deserves a spoken answer: the microphone opens by itself - once the
       question has sounded, so that the phone does not answer its own voice. */
    speak(message.text, () => startMicrophone(message.id));
    return;
  }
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
}

/* --------------------------------------------------------- test emulation */
/* Everything the bridge does, without the bridge: a phone can be checked before there is
   a server - the chat answers, the plan renders, the voice speaks and the television gets a
   test card instead of the Archicad desktop. */
const demo = {
  /* `?demo=1` (a browser) and `NativeApp.isDemo()` (the application) open the page without a
     server at all; the switch itself is remembered on the phone. */
  watch: null,
  on: localStorage.getItem("archicad.demo") === "1"
      || /[?&]demo=1(&|$)/.test(location.search)
      || !!(window.NativeApp && window.NativeApp.isDemo && window.NativeApp.isDemo()),
  stream: false,
  tvUrl: "",
  reply(text) {
    const phrase = String(text).toLowerCase();
    if (phrase.includes("3d") || phrase.includes("покажи")) {
      return "Показываю модель в 3D. В демо-режиме телевизор получает тестовую таблицу, " +
             "а не рабочий стол Archicad.";
    }
    if (phrase.includes("поставь") || phrase.includes("кресло") || phrase.includes("диван")) {
      return "Объект поставлен — в демо-режиме модель не меняется, но план и ответ выглядят " +
             "как в настоящей работе.";
    }
    if (phrase.includes("привет") || phrase.includes("здравствуй")) {
      return "Привет! Я агент Archicad в демо-режиме: сервер не подключён, но чат, голос и " +
             "телевизор уже работают.";
    }
    return "Принято: «" + text + "». Это демо-ответ: подключите сервер в настройках, и я " +
           "отвечу по-настоящему.";
  },
  state() {
    return {
      server: {bridge: "демо", host: "демо", clients: 1, continuous: false, version: "demo"},
      archicad: {running: true, instances: [{port: 19723, name: "Archicad (демо)"}]},
      agent: {listening: true, secondsAgo: 0},
      tv: {stream: this.stream ? {status: "demo", fps: 2} : null,
           urls: this.tvUrl ? [this.tvUrl] : []},
      mobile: {page: "/mobile", chat: "/mobile/chat", discovery: "/mobile/discovery"},
    };
  },
  answer(text) {
    setTimeout(() => {
      addMessage("agent", this.reply(text));
      speak(this.reply(text));
    }, 650);
  },
};

async function demoGet(url) {
  if (url.includes("/mobile/state")) return demo.state();
  if (url.includes("/mobile/discovery")) {
    return {tv: null, candidates: [], urls: demo.tvUrl ? [demo.tvUrl] : [],
            note: "демо", hint: "Демо: телевизор получает тестовую таблицу."};
  }
  throw new Error("демо: неизвестный запрос " + url);
}

async function demoPost(url, body) {
  const text = (body && body.text) || "";
  if (url.includes("/mobile/voice")) {
    const answer = demo.reply(text);
    setTimeout(() => { addMessage("agent", answer); speak(answer); }, 650);
    return {text: text, spoken: answer,
            plan: {path: "tool", name: "archicad_object_add", steps: [{tool: "archicad_object_add"}]}};
  }
  if (url.includes("/mobile/chat")) { demo.answer(text); return {ok: true, queued: true}; }
  if (url.includes("/mobile/run")) return {ok: true, steps: (body.steps || []).length};
  if (url.includes("/mobile/tv")) {
    const action = String((body && body.action) || "");
    if (action === "stop") {
      demo.stream = false;
      if (window.NativeApp && window.NativeApp.stopDemoTv) window.NativeApp.stopDemoTv();
      $("testcard").classList.add("hidden");
      return {action: "stop", stream: null};
    }
    demo.stream = true;
    if (window.NativeApp && window.NativeApp.startDemoTv) {
      demo.tvUrl = window.NativeApp.startDemoTv() || "";
    }
    showTestCard();
    return {action: "start", stream: {status: "demo"}, urls: demo.tvUrl ? [demo.tvUrl] : []};
  }
  if (url.includes("/mobile/pair")) {
    return {ok: true, path: "/tv?code=demo", note: "демо"};
  }
  if (url.includes("/mobile/login")) return {ok: true, required: false};
  if (url.includes("/mobile/logout")) return {ok: true};
  throw new Error("демо: неизвестный запрос " + url);
}

function showTestCard() {
  $("testcardTime").textContent = new Date().toLocaleString("ru-RU");
  $("testcardUrl").textContent = demo.tvUrl || (location.origin + "/demo/tv");
  $("testcardOk").classList.add("hidden");
  $("testcardAsk").classList.remove("hidden");
  $("testcard").classList.remove("hidden");
  $("testcardAlt").classList.add("hidden");
  watchTheTelevision();
  // A phone may hold several addresses (Wi-Fi and a VPN); the television needs the Wi-Fi one.
  if (window.NativeApp && window.NativeApp.demoTvStatus) {
    try {
      const status = JSON.parse(window.NativeApp.demoTvStatus() || "{}");
      const others = (status.addresses || []).filter((item) => !demo.tvUrl.includes(item));
      if (others.length) {
        $("testcardAlt").textContent = "Если не откроется: " +
          others.map((item) => "http://" + item + ":8767/tv").join("  ·  ");
        $("testcardAlt").classList.remove("hidden");
      }
    } catch (error) { /* no answer: one address is enough */ }
  }
}

/* The phone cannot switch the television on: it can only notice when the television
   asks for the test card, and say so out loud. */
function watchTheTelevision() {
  if (demo.watch) { clearInterval(demo.watch); demo.watch = null; }
  if (!window.NativeApp || !window.NativeApp.demoTvStatus) return;
  demo.watch = setInterval(() => {
    if ($("testcard").classList.contains("hidden")) {
      clearInterval(demo.watch);
      demo.watch = null;
      return;
    }
    let status = {};
    try { status = JSON.parse(window.NativeApp.demoTvStatus() || "{}"); } catch (error) { /* none */ }
    if (status.hits > 0) {
      $("testcardAsk").classList.add("hidden");
      $("testcardOk").classList.remove("hidden");
      $("demoNote").textContent = "Телевизор видит телефон: тестовая карточка на его экране.";
      clearInterval(demo.watch);
      demo.watch = null;
    }
  }, 1500);
}
$("testcard").onclick = () => $("testcard").classList.add("hidden");

function setDemo(on) {
  demo.on = !!on;
  localStorage.setItem("archicad.demo", demo.on ? "1" : "0");
  $("demoToggle").textContent = "Демо-режим: " + (demo.on ? "вкл" : "выкл");
  $("demoToggle").classList.toggle("gold", demo.on);
  $("demoNote").textContent = demo.on
    ? "Сервер не нужен: чат, голос, план и телевизор работают на этом телефоне."
    : "Демо выключено: приложение снова работает с настоящим сервером.";
  addSystem(demo.on ? "Демо-режим включён: сервер не подключён."
                    : "Демо-режим выключен: работает сервер.");
  refresh();
  if (demo.on) { if (events) { try { events.close(); } catch (error) { /* closed */ } events = null; } }
  else { connect(); }
}
$("demoToggle").onclick = () => setDemo(!demo.on);
$("demoTv").onclick = async () => {
  if (!demo.on) setDemo(true);
  await post("/mobile/tv", {action: "start"});
  const address = demo.tvUrl || (location.origin + "/demo/tv");
  $("demoNote").textContent = demo.tvUrl
    ? "Телефон раздаёт тестовую карточку. На телевизоре откройте в браузере: " + address +
      ". Сам телевизор ничего не включит."
    : "Телефон не увидел локальный адрес Wi-Fi: подключитесь к домашней сети и нажмите снова.";
};

/* -------------------------------------------------------------------- http */
async function get(url) {
  if (demo.on) return demoGet(url);
  const response = await fetch(url, {cache: "no-store"});
  if (response.status === 401) { showGate(); throw new Error("нужен код доступа"); }
  if (!response.ok) throw new Error("HTTP " + response.status);
  return response.json();
}

async function post(url, body) {
  if (demo.on) return demoPost(url, body);
  const response = await fetch(url, {method: "POST", headers: {"Content-Type": "application/json"},
                                    body: JSON.stringify(body || {})});
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) { showGate(); throw new Error("нужен код доступа"); }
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
    const demoMode = state.server.version === "demo";
    chip("chipServer", true, demoMode ? "демо" : "мост",
         demoMode ? "Демо-режим: сервер не подключён" : (state.server.host || "мост"));
    chip("chipAgent", state.agent.listening,
         state.agent.listening ? (demoMode ? "демо" : "агент слушает") : "агент",
         state.agent.listening ? (demoMode ? "Ответы показывает эмулятор"
                                           : "Агент на связи: фразы уходят ему")
                               : "Агент не слушает: фраза идёт маршрутизатору");
    chip("chipArchicad", state.archicad.running, "Archicad",
         state.archicad.running ? "Archicad открыт" : "Archicad не запущен");
    chip("chipTv", !!state.tv.stream, "ТВ", state.tv.stream ? "Поток на телевизор идёт" : "Поток остановлен");
    $("serverLine").textContent = state.server.bridge || location.host;
    $("about").textContent = (demoMode ? "Страница /mobile · демо, без сервера"
                                       : "Страница /mobile · мост " + (state.server.version || "")) +
      " · страниц: " + state.server.clients;
    $("urls").innerHTML = (state.tv.urls || []).map((url) => "<li>" + escapeHtml(url) + "</li>").join("");
  } catch (error) {
    if (!$("gate").classList.contains("hidden")) return;
    chip("chipServer", false, "нет связи", "Мост не отвечает");
  }
}

/* ------------------------------------------------------------------- voice */
/* Two voices answer: a woman's and a man's. In the application both come from a neural model
   that lives in the phone and needs no network (SuperTonic 3); in a browser they are the
   system's voices with the pitch and pace that tell one from the other. */
const VOICES = {
  female: {name: "Женский", pitch: 1.12, rate: 1.00},
  male: {name: "Мужской", pitch: 0.80, rate: 0.95},
};

function voiceTuning() {
  if (!window.NativeTts || !window.NativeTts.tuning) return null;
  try { return JSON.parse(window.NativeTts.tuning() || "{}"); } catch (error) { return null; }
}

function chosenSlot() {
  const tuning = voiceTuning();
  if (tuning && tuning.slot) return tuning.slot === "male" ? "male" : "female";
  return localStorage.getItem("archicad.slot") === "male" ? "male" : "female";
}

function loadVoices() {
  if (!window.NativeTts && window.speechSynthesis) {
    voices = window.speechSynthesis.getVoices().map((item) => (
      {name: item.name, lang: item.lang, voice: item}));
  }
  drawVoices();
}

function drawVoices() {
  const slot = chosenSlot();
  const tuning = voiceTuning();
  const box = $("voiceSlots");
  box.innerHTML = "";
  ["female", "male"].forEach((group) => {
    const node = document.createElement("button");
    node.className = "btn" + (slot === group ? " gold" : "");
    node.textContent = VOICES[group].name;
    node.onclick = () => chooseVoice(group);
    box.appendChild(node);
  });
  const model = tuning && tuning.engine === "supertonic" ? " · SuperTonic 3, без интернета" : "";
  $("voiceSlotNote").textContent = (slot === "male" ? "Мужской" : "Женский") + " голос" + model +
    ". Нажмите, чтобы послушать.";
  /* The browser's own voices matter only in a browser; the application carries its own. */
  $("browserVoices").hidden = !!window.NativeTts;
  if (window.NativeTts) return;
  const select = $("voice");
  const ru = voices.filter((item) => /^ru/i.test(item.lang || ""));
  const list = (ru.length ? ru : voices).slice(0, 24);
  select.innerHTML = list.length
    ? list.map((item) => '<option value="' + item.name + '">' + escapeHtml(item.name) + "</option>").join("")
    : "<option>голосов нет</option>";
  if (voiceName) select.value = voiceName;
  if (!voiceName && list.length) { voiceName = list[0].name; select.value = voiceName; }
  select.onchange = () => {
    voiceName = select.value;
    localStorage.setItem("archicad.voice", voiceName);
    speak("Это голос для ответов агента.", null, true);
  };
}

function chooseVoice(slot) {
  if (window.NativeTts && window.NativeTts.setSlot) window.NativeTts.setSlot(slot);
  else localStorage.setItem("archicad.slot", slot);
  drawVoices();
  speak("Так звучат мои ответы — " + VOICES[slot].name.toLowerCase() + " голос.", null, true);
}

/* The microphone is closed while the agent speaks: a phone that hears its own answer takes
   it for the next question. Whatever was listening before opens again once the voice is silent;
   a request to listen that arrives during the answer waits for its end. */
let speaking = false;         // the agent's voice is sounding (or about to)
let speechPending = false;    // the application was asked to speak and has not begun yet
let speechDone = null;        // what to run when the voice falls silent
let micWanted = false;        // the microphone was open and has to open again
let speechWatchdog = 0;

function muteMicrophone() {
  if (speaking) return;
  speaking = true;
  micWanted = micWanted || listening;
  setListening(false);
  if (window.NativeSpeech) window.NativeSpeech.stop();
  if (recognition) { try { recognition.stop(); } catch (error) { /* already stopped */ } }
}

function unmuteMicrophone() {
  speaking = false;
  speechPending = false;
  clearTimeout(speechWatchdog);
  if (!micWanted) return;
  micWanted = false;
  if (mode === "voice") startMicrophone(pendingId);
}

/* speak(text, after, force): say the text; `after` runs when the voice is silent again.
   `force` speaks even in the typing mode - for a test of the voice. */
function speak(text, after, force) {
  const done = () => { unmuteMicrophone(); if (after) after(); };
  if (mode !== "voice" && !force) { if (after) after(); return; }
  muteMicrophone();
  speechPending = true;
  speechDone = done;
  if (window.NativeTts) {
    window.NativeTts.speak(text);
    /* Should the application never answer, the microphone must not stay closed for good. */
    clearTimeout(speechWatchdog);
    speechWatchdog = setTimeout(() => { if (speechPending) onNativeTtsState(false); },
                                20000 + text.length * 120);
    return;
  }
  if (!text || !window.speechSynthesis) { done(); return; }
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.lang = "ru-RU";
  utterance.pitch = VOICES[chosenSlot()].pitch;
  utterance.rate = VOICES[chosenSlot()].rate;
  const chosen = voices.find((item) => item.name === voiceName);
  if (chosen && chosen.voice) utterance.voice = chosen.voice;
  utterance.onstart = () => { speechPending = false; };
  utterance.onend = done;
  utterance.onerror = done;
  window.speechSynthesis.cancel();
  window.speechSynthesis.speak(utterance);
}

/* The application reports true when its voice starts and false when it has ended. A false that
   belongs to an earlier sentence (stopped by a newer one) is not the end of the newer one. */
function onNativeTtsState(active) {
  if (active) { speechPending = false; return; }
  if (speechPending) return;
  if (speechDone) { const done = speechDone; speechDone = null; done(); }
}
window.onNativeTtsState = onNativeTtsState;

function stopSpeaking() {
  speaking = false;
  speechPending = false;
  speechDone = null;
  micWanted = false;
  clearTimeout(speechWatchdog);
  if (window.NativeTts) window.NativeTts.stop();
  if (window.speechSynthesis) window.speechSynthesis.cancel();
}

/* --------------------------------------------------------------- the modes */
function setMode(next, announce = true) {
  mode = next === "type" ? "type" : "voice";
  localStorage.setItem("archicad.mode", mode);
  const voice = mode === "voice";
  $("modeVoice").classList.toggle("on", voice);
  $("modeType").classList.toggle("on", !voice);
  $("mic").hidden = !voice;
  $("send").hidden = voice;
  $("text").disabled = voice;
  $("text").placeholder = voice ? "Голосовой режим — скажите команду" : "Напишите агенту…";
  if (!voice) { stopMicrophone(); stopSpeaking(); }
  if (announce) {
    addSystem(voice ? "Голосовой режим: говорите, ответы звучат."
                    : "Режим печати: микрофон выключен, ответы только текстом.");
  }
}

$("modeVoice").onclick = () => setMode("voice");
$("modeType").onclick = () => setMode("type");

/* --------------------------------------------------------------------- mic */
function startMicrophone(forAgent) {
  if (mode !== "voice") return;
  if (speaking) { pendingId = forAgent || pendingId; micWanted = true; return; }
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

function stopMicrophone() {
  micWanted = false;
  setListening(false);
  pendingId = null;
  if (window.NativeSpeech) window.NativeSpeech.stop();
  if (recognition) { try { recognition.stop(); } catch (error) { /* already stopped */ } }
}

function setListening(on) {
  listening = !!on;
  $("mic").classList.toggle("listening", listening);
  $("mic").textContent = listening ? "■" : "●";
}

window.onNativeSpeech = function (text) {
  setListening(false);
  if (speaking) return;          // the last words the closed microphone caught were the agent's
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
function connect() {
  if (events) { try { events.close(); } catch (error) { /* already closed */ } }
  events = new EventSource("/events");
  events.onopen = () => refresh();
  events.onerror = () => chip("chipServer", false, "нет связи", "Мост не отвечает");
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
    } else if (message.type === "listen" && mode === "voice") {
      startMicrophone(message.id);
    } else if (message.type === "tv") {
      refresh();
    }
  };
}

/* -------------------------------------------------------------------- gate */
function showGate() {
  $("sheet").classList.add("hidden");
  $("gate").classList.remove("hidden");
  $("code").value = "";
  $("gateError").textContent = "";
  setTimeout(() => $("code").focus(), 60);
}

async function unlock() {
  const code = $("code").value;
  $("gateError").textContent = "";
  try {
    await post("/mobile/login", {code: code});
    $("gate").classList.add("hidden");
    connect();
    refresh();
  } catch (error) {
    $("gateError").textContent = error.message;
  }
}

$("unlock").onclick = unlock;
$("code").onkeydown = (event) => { if (event.key === "Enter") unlock(); };
$("relogin").onclick = showGate;
$("logout").onclick = async () => {
  try { await post("/mobile/logout", {}); } catch (error) { /* the cookie is gone anyway */ }
  showGate();
};

/* ------------------------------------------------------------- settings */
$("gear").onclick = () => { $("sheet").classList.remove("hidden"); loadVoices(); };
$("close").onclick = () => $("sheet").classList.add("hidden");
$("refresh").onclick = refresh;
$("serverSettings").onclick = () => {
  if (window.NativeApp) window.NativeApp.openServerSettings();
  else addSystem("Адрес сервера меняется в приложении: Настройки → Компьютер с Archicad.");
};
$("wifiSettings").onclick = () => {
  if (window.NativeApp) window.NativeApp.openWifiSettings();
  else addSystem("Настройки Wi-Fi — в системе телефона.");
};
$("testVoice").onclick = () => {
  $("testVoice").textContent = "Говорю…";
  speak("Проверка голоса: агент готов отвечать.", () => {
    $("testVoice").textContent = "Проверить голос";
  }, true);
};

async function findTv() {
  $("wifiNote").textContent = "Ищу телевизор…";
  try {
    let data = null;
    if (window.NativeApp && window.NativeApp.findTv) {
      data = JSON.parse(window.NativeApp.findTv() || "null");
    }
    if (!data) data = await get("/mobile/discovery");
    const lines = [];
    if (data.ssdp && data.ssdp.length) lines.push("SSDP: " + data.ssdp.join(", "));
    else if (data.tv) lines.push("ARP: " + data.tv.ip + " " + data.tv.mac);
    else lines.push("Телевизор не ответил: проверьте, что он в той же сети.");
    (data.urls || []).forEach((url) => lines.push("На телевизоре: " + url));
    $("wifiNote").textContent = lines.join("\\n");
  } catch (error) { $("wifiNote").textContent = error.message; }
}

$("findTv").onclick = findTv;

let pairUrl = "";
$("pair").onclick = async () => {
  try {
    const data = await post("/mobile/pair", {});
    pairUrl = location.origin + data.path;
    $("tvNote").textContent = "Ссылка на 10 минут, для одного входа: " + pairUrl;
    $("copyPair").hidden = false;
  } catch (error) { $("tvNote").textContent = error.message; }
};
$("copyPair").onclick = () => {
  if (window.NativeApp && window.NativeApp.copy) window.NativeApp.copy(pairUrl);
  $("tvNote").textContent = "Скопировано: " + pairUrl;
};

async function tv(action, note) {
  try {
    const answer = await post("/mobile/tv", {action: action});
    $("tvNote").textContent = note || JSON.stringify(answer.stream || answer.display || answer);
    refresh();
  } catch (error) { $("tvNote").textContent = error.message; }
}
/* ------------------------------------------------------- DLNA: no address to type */
let dlnaList = [];

$("dlnaScan").onclick = async () => {
  if (!window.NativeApp || !window.NativeApp.dlnaScan) {
    $("tvNote").textContent = "Поиск телевизора работает в приложении: в браузере адрес придётся ввести.";
    return;
  }
  $("tvNote").textContent = "Ищу телевизор в сети… (до 10 секунд)";
  $("dlnaNote").textContent = "";
  $("dlnaNote").hidden = true;
  await new Promise((resolve) => setTimeout(resolve, 60));
  const hint = $("dlnaHint").value.trim();
  try {
    const scan = JSON.parse(window.NativeApp.dlnaScan(hint) || "{}");
    dlnaList = scan.tvs || [];
    $("dlnaNote").textContent = scan.note || "";
    $("dlnaNote").hidden = !(scan.note || dlnaList.length);
  } catch (error) { dlnaList = []; }
  const select = $("dlnaTv");
  select.innerHTML = dlnaList.map((item) =>
    '<option value="' + escapeHtml(item.control) + '">' + escapeHtml(item.name) + "</option>"
  ).join("");
  select.classList.toggle("hidden", dlnaList.length === 0);
  $("dlnaHint").hidden = dlnaList.length > 0;
  $("tvNote").textContent = dlnaList.length
    ? "Нашёл: " + dlnaList.map((item) => item.name).join(", ") +
      ". Теперь «Отправить на телевизор» — на телевизоре ничего вводить не нужно."
    : "Телевизор не отозвался. Проверьте, что он в той же сети, и выключите VPN на телефоне.";
};

$("dlnaPush").onclick = async () => {
  if (!window.NativeApp || !window.NativeApp.dlnaPush) {
    $("tvNote").textContent = "Отправка работает в приложении.";
    return;
  }
  const control = $("dlnaTv").value || (dlnaList[0] && dlnaList[0].control);
  if (!control) {
    $("tvNote").textContent = "Сначала найдите телевизор — кнопка «Найти телевизор».";
    return;
  }
  try {
    const target = await dlnaTarget();
    const answer = JSON.parse(window.NativeApp.dlnaPush(
      control, target.url, target.mime, target.title) || "{}");
    $("tvNote").textContent = answer.ok
      ? "Отправлено (" + target.url + "): на телевизоре должна появиться картинка. Если экран " +
        "остался прежним — телевизор не понимает этот формат, и тогда нужно приложение на ТВ."
      : "Не получилось (" + target.url + "): " + answer.error;
  } catch (error) {
    $("tvNote").textContent = "Не получилось: " + error.message;
  }
};

/* What the television is told to open: the workspace when there is a bridge, the test
   card when the phone is on its own. */
async function dlnaTarget() {
  if (demo.on) {
    const card = window.NativeApp.demoCardUrl ? window.NativeApp.demoCardUrl() : "";
    if (!card) throw new Error("телефон не раздаёт тестовую карточку");
    return {url: card, mime: "image/jpeg", title: "Archicad Hub · тест"};
  }
  const pair = await post("/mobile/pair", {});
  const token = pair.token || "";
  return {url: location.origin + "/stream.mjpg?token=" + encodeURIComponent(token),
          mime: "video/x-motion-jpeg", title: "Archicad Hub"};
}

$("tvStart").onclick = () => tv("start", "Поток запущен: откройте адрес на телевизоре.");
$("tvProject").onclick = () => tv("project", "Выберите телевизор в панели Windows.");
$("tvStop").onclick = () => tv("stop", "Поток остановлен.");

/* ------------------------------------------------------------------- wires */
$("send").onclick = () => send($("text").value);
$("text").onkeydown = (event) => { if (event.key === "Enter") send($("text").value); };
$("mic").onclick = () => { if (listening) { stopMicrophone(); } else { startMicrophone(null); } };

setMode(mode, false);
$("demoToggle").textContent = "Демо-режим: " + (demo.on ? "вкл" : "выкл");
$("demoToggle").classList.toggle("gold", demo.on);
if (demo.on) {
  localStorage.setItem("archicad.demo", "1");
  addSystem("Демо-режим: сервер не нужен. Скажите или напишите что-нибудь — я отвечу здесь.");
}
loadVoices();
drawVoices();
if (window.speechSynthesis) window.speechSynthesis.onvoiceschanged = loadVoices;
refresh();
if (!demo.on) connect();
setInterval(refresh, 10000);
</script>
</body>
</html>
"""
