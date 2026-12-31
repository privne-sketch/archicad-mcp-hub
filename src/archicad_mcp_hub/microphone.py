"""An external microphone on the computer: DJI Mic Mini, a USB mic, anything the OS knows.

The room setup is: the workspace is on the TV, the person is on the couch with a wireless
microphone whose receiver is plugged into the computer, and the words must reach the agent
without touching the TV. Two facts shape this module.

1. **Speech is recognised in the browser, and the browser recognises the system's default
   input.** ``webkitSpeechRecognition`` takes no device id, so «use the DJI» means «the DJI
   receiver is the default recording device of the OS». :func:`list_devices` shows what the OS
   sees, :func:`match_device` picks the one that was named, :func:`open_sound_settings` opens
   the one place where that default is chosen, and the TV page measures the level of every
   device so the answer says *which microphone actually hears the room* - that is the honest
   proof, not a claim.

2. **Hands-free is the point of a wireless mic.** With the receiver on the computer there is no
   remote to press, so the page keeps a continuous recognition session open and every finished
   phrase goes to the agent as a task (``archicad_voice_task`` picks it up). The toggle lives in
   the page and in :func:`archicad_mcp_hub.voice.continuous`.

Nothing here talks to undocumented audio APIs: the devices are read with the tools the system
already has (PowerShell, ``system_profiler``, ``arecord``), and the default device is chosen in
the system's own sound settings.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
from typing import Any

# Words that mark a capture endpoint among all audio endpoints (Windows lists speakers too).
CAPTURE_WORDS = ("microphone", "mic", "микрофон", "input", "вход", "line", "audio device",
                 "usb audio", "dji", "rode", "sennheiser", "shure", " headset", "гарнитур")
RENDER_WORDS = ("speaker", "speakers", "headphones", "динамик", "наушник", "output", "выход")

WINDOWS_DEVICES = [
    "powershell", "-NoProfile", "-NonInteractive", "-Command",
    "Get-PnpDevice -Class AudioEndpoint -PresentOnly | "
    "Select-Object FriendlyName,InstanceId,Status | ConvertTo-Json -Compress",
]
SOUND_SETTINGS = "ms-settings:sound"


class MicrophoneError(RuntimeError):
    """No microphone could be found or chosen."""


def _run(command: list[str], timeout: float = 20.0) -> tuple[int, str]:
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                                check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return result.returncode, (result.stdout or "").strip()


def parse_windows_devices(text: str) -> list[dict[str, str]]:
    """``Get-PnpDevice ... | ConvertTo-Json`` output as ``[{name, id, status, kind}]``."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    rows = data if isinstance(data, list) else [data]
    devices = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("FriendlyName") or "").strip()
        if not name:
            continue
        devices.append({
            "name": name,
            "id": str(row.get("InstanceId") or ""),
            "status": str(row.get("Status") or ""),
            "kind": kind_of(name),
        })
    return devices


def parse_linux_devices(text: str) -> list[dict[str, str]]:
    """``arecord -l`` output: ``card 1: Mic [USB Audio Device], device 0: USB Audio [...]``."""
    devices = []
    for line in (text or "").splitlines():
        match = re.match(r"\s*card\s+(\d+):\s*(.+?)\s*\[(.*?)\]", line)
        if not match:
            continue
        card, name, description = match.groups()
        devices.append({"name": name.strip(), "id": f"card{card}", "status": "present",
                        "kind": kind_of(f"{name} {description}"), "description": description})
    return devices


def kind_of(name: str) -> str:
    """``capture`` for microphones, ``render`` for speakers, ``unknown`` otherwise."""
    lowered = (name or "").casefold()
    if any(word in lowered for word in CAPTURE_WORDS):
        return "capture"
    if any(word in lowered for word in RENDER_WORDS):
        return "render"
    return "unknown"


def list_devices() -> dict[str, Any]:
    """Audio endpoints the operating system reports, capture devices first.

    Windows: ``Get-PnpDevice -Class AudioEndpoint``. Linux: ``arecord -l``. Other systems:
    an empty list with a note, because the browser page still enumerates its own devices and
    reports them with levels.
    """
    if os.name == "nt":
        code, output = _run(WINDOWS_DEVICES)
        devices = parse_windows_devices(output) if code == 0 else []
        source = "windows"
        note = None if devices else ("PowerShell не вернул аудиоустройства: откройте "
                                     "ms-settings:sound и посмотрите список вручную.")
    elif _has("arecord"):
        code, output = _run(["arecord", "-l"])
        devices = parse_linux_devices(output) if code == 0 else []
        source, note = "arecord", None if devices else "arecord -l не нашёл устройств записи."
    else:
        devices, source = [], None
        note = ("Список устройств этой системы не читается штатными средствами: страница "
                "моста покажет свои устройства с уровнем сигнала.")
    devices.sort(key=lambda item: (item["kind"] != "capture", item["name"]))
    return {"devices": devices, "source": source, "note": note,
            "capture": [item for item in devices if item["kind"] == "capture"]}


def _has(program: str) -> bool:
    from shutil import which

    return which(program) is not None


def match_device(devices: list[dict], query: str = "") -> dict[str, Any]:
    """Pick a device by name; an empty query picks the first capture device.

    Matching is a case-insensitive substring first, then the closest name, so «dji» finds
    «Microphone (DJI Mic Mini)» and a typo still lands on the right device.
    """
    wanted = (query or "").casefold().strip()
    capture = [item for item in devices if item.get("kind") == "capture"] or list(devices)
    if not wanted:
        return {"device": capture[0] if capture else None, "query": query or None,
                "how": "first capture device" if capture else None}
    for item in capture:
        if wanted in item["name"].casefold():
            return {"device": item, "query": query, "how": "substring"}
    names = [item["name"] for item in capture]
    close = difflib.get_close_matches(query, names, n=1, cutoff=0.4)
    if close:
        chosen = next(item for item in capture if item["name"] == close[0])
        return {"device": chosen, "query": query, "how": "closest name"}
    raise MicrophoneError(
        f"Микрофон «{query}» не найден. Доступные: "
        + (", ".join(names) if names else "нет устройств записи") + ".")


def open_sound_settings() -> dict[str, Any]:
    """Open the system's sound settings, where the default recording device is chosen."""
    if os.name != "nt":
        return {"ok": False, "command": None,
                "note": "На этой системе откройте настройки звука вручную и выберите "
                        "устройство записи по умолчанию."}
    code, output = _run(["explorer.exe", SOUND_SETTINGS])
    return {"ok": code == 0, "command": f"explorer.exe {SOUND_SETTINGS}", "output": output,
            "note": "В «Звук → Ввод» выберите приёмник беспроводного микрофона как устройство "
                    "по умолчанию — распознавание в браузере слушает именно его."}


def listening_note(device: str = "") -> str:
    """What to tell the user about which microphone the recognition will hear."""
    if device:
        return (f"Распознавание слушает устройство записи по умолчанию. Убедитесь, что это "
                f"«{device}»: страница моста показывает уровень каждого устройства, и уровень "
                f"должен двигаться, когда вы говорите.")
    return ("Распознавание слушает устройство записи по умолчанию системы. Если микрофонов "
            "несколько, выберите нужный в настройках звука и проверьте уровень на странице моста.")


__all__ = [
    "CAPTURE_WORDS",
    "MicrophoneError",
    "RENDER_WORDS",
    "SOUND_SETTINGS",
    "WINDOWS_DEVICES",
    "kind_of",
    "list_devices",
    "listening_note",
    "match_device",
    "open_sound_settings",
    "parse_linux_devices",
    "parse_windows_devices",
]
