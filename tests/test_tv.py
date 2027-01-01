"""TV: the workspace on the room's screen, and the remote as the input device."""

from __future__ import annotations

import asyncio
import io
import json
import subprocess
import time
import urllib.error
import urllib.request

import pytest

from archicad_mcp_hub import router, server, tv, voice, voicebridge
from archicad_mcp_hub.tv import TVError

ARP_WINDOWS = """Interface: 192.168.1.5 --- 0x3
  192.168.1.10         58-5e-2f-c8-e2-90     dynamic
  192.168.1.1          00-11-32-aa-bb-cc     dynamic
  224.0.0.251          01-00-5e-00-00-fb     static"""
ARP_LINUX = """? (192.168.1.10) at 58:5e:2f:c8:e2:90 [ether] on wlan0
? (192.168.1.1) at 00:11:32:aa:bb:cc [ether] on wlan0"""


def _payload(result):
    data = getattr(result, "structured_content", None)
    if data is not None:
        return data
    return json.loads(result.content[0].text)


def call(name, arguments=None):
    try:
        return _payload(asyncio.run(server.mcp.call_tool(name, arguments or {})))
    except Exception as exc:
        return {"error": str(exc)}


@pytest.fixture(autouse=True)
def point_tools_at_the_fake(archicad, monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_PORT", str(archicad.port))
    yield


# --------------------------------------------------------------------------- #
# Network
# --------------------------------------------------------------------------- #
def test_arp_is_parsed_in_both_formats():
    windows = tv.arp_entries(ARP_WINDOWS)
    assert [(entry["ip"], entry["mac"]) for entry in windows][:2] == [
        ("192.168.1.10", "58:5E:2F:C8:E2:90"), ("192.168.1.1", "00:11:32:AA:BB:CC")]
    assert tv.arp_entries(ARP_LINUX)[0]["ip"] == "192.168.1.10"


def test_find_tv_matches_the_full_mac_or_the_vendor_prefix():
    assert tv.find_tv(ARP_WINDOWS, "58:5E:2F:C8:E2:90")["tv"]["ip"] == "192.168.1.10"
    assert tv.find_tv(ARP_WINDOWS, "58-5e-2f")["tv"]["ip"] == "192.168.1.10"  # the sticker's OUI
    missing = tv.find_tv(ARP_WINDOWS, "AA:BB:CC")
    assert missing["tv"] is None and "не найден" in missing["note"]
    everything = tv.find_tv(ARP_WINDOWS, "")
    assert everything["tv"] is None and len(everything["candidates"]) == 3
    assert "ARCHICAD_MCP_TV_MAC" in everything["note"]


def test_lan_addresses_and_the_tv_url():
    addresses = tv.lan_addresses()
    assert isinstance(addresses, list)
    assert tv.tv_url("192.168.1.5", 8766) == "http://192.168.1.5:8766/tv"


# --------------------------------------------------------------------------- #
# The remote
# --------------------------------------------------------------------------- #
def test_remote_keys_map_to_view_navigation_and_voice():
    assert tv.remote_action("ArrowRight") == {
        "key": "ArrowRight", "action": "next", "label": "Следующий лист",
        "executes": True, "menuAction": 20743}
    assert tv.remote_action("ArrowLeft")["menuAction"] == 20741
    assert tv.remote_action("MediaPlayPause")["action"] == "toggle_3d"
    assert tv.remote_action("Enter")["action"] == "voice"
    assert tv.remote_action("Enter")["executes"] is False
    unknown = tv.remote_action("KeyA")
    assert unknown["action"] == "unknown" and "не назначена" in unknown["note"]


def test_every_executable_remote_action_is_a_view_command():
    """A keypress must never be able to change the project."""
    for entry in tv.remote_keys():
        if entry["executes"]:
            assert entry["action"] in tv.MENU_ACTIONS
            assert entry["menuAction"] in (20741, 20743, 1805)  # previous/next layout, 3D
        if entry["action"] == "voice":
            assert entry["executes"] is False


def test_remote_page_has_the_keys_voice_and_the_stream():
    page = tv.tv_page()
    assert "/stream.mjpg" in page and "/tv/key" in page and "/tv/listen" in page
    # The moving picture: H.264 through the browser's media source, JPEG as the fallback.
    for needle in ('id="video"', "MediaSource", "/stream.mp4", "startMjpeg", "avc1.42E01E",
                   "#screen [hidden]"):
        assert needle in page, needle
    assert "SpeechRecognition" in page  # the browser's recognition when the TV browser has it
    assert "overscan" in page  # written for a TV panel, not for a desktop browser
    assert "MediaPlayPause" in page and "Enter" in page


# --------------------------------------------------------------------------- #
# Windows projection
# --------------------------------------------------------------------------- #
def test_display_switch_uses_windows_own_switcher(monkeypatch):
    run = []
    monkeypatch.setattr(tv.os, "name", "nt")
    monkeypatch.setattr(tv, "_run", lambda command, timeout=15.0: (run.append(command) or True, ""))
    report = tv.display_switch("extend")
    assert report["ok"] and report["command"] == "DisplaySwitch.exe /extend"
    assert run == [["DisplaySwitch.exe", "/extend"]]
    with pytest.raises(TVError):
        tv.display_switch("both")


def test_display_switch_and_the_panel_say_so_outside_windows(monkeypatch):
    monkeypatch.setattr(tv.os, "name", "posix")
    assert tv.display_switch("duplicate")["ok"] is False
    assert "только в Windows" in tv.display_switch("duplicate")["note"]
    assert tv.open_connect_panel()["ok"] is False


def test_open_connect_panel_opens_the_miracast_pane(monkeypatch):
    monkeypatch.setattr(tv.os, "name", "nt")
    seen = []
    monkeypatch.setattr(tv, "_run", lambda command, timeout=15.0: (seen.append(command) or True, ""))
    report = tv.open_connect_panel()
    assert report["ok"] and seen == [["explorer.exe", tv.CONNECT_PANEL]]
    assert "Screen Cast" in report["note"]


# --------------------------------------------------------------------------- #
# The stream
# --------------------------------------------------------------------------- #
def _png() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (64, 32), (20, 40, 60)).save(buffer, "PNG")
    return buffer.getvalue()


def test_stream_produces_jpeg_frames():
    stream = tv.TVStream(fps=10, quality=80, width=32, capture=lambda: (_png(), 64, 32))
    stream.start()
    try:
        frame = stream.frame(timeout=5)
    finally:
        stream.stop()
    assert frame is not None
    data, stamp = frame
    assert data[:2] == b"\xff\xd8"  # JPEG, not the PNG the capture returned
    assert stamp > 0 and stream.frames >= 1


def test_stream_reports_a_capture_error_instead_of_dying():
    def broken():
        raise RuntimeError("screen is locked")

    stream = tv.TVStream(fps=10, capture=broken).start()
    try:
        assert stream.frame(timeout=0.5) is None
    finally:
        stream.stop()
    assert stream.status()["error"] == "screen is locked"
    assert stream.status()["running"] is False


def test_mjpeg_headers_describe_the_stream():
    head, part = tv.mjpeg_headers()
    assert b"multipart/x-mixed-replace" in head and b"boundary=archicadframe" in head
    assert part.endswith(b"Content-Length: ")


def test_h264_command_cuts_fragments_for_a_low_latency_playback():
    """Keyframes every half second start fragments; no B-frames; raw frames in, MP4 out."""
    command = tv.h264_command("ffmpeg", "libx264", 1280, 720, fps=25)
    assert command[:2] == ["ffmpeg", "-hide_banner"] and command[-1] == "pipe:1"
    assert command[command.index("-s") + 1] == "1280x720" and "-r" in command
    assert command[command.index("-bf") + 1] == "0"
    assert command[command.index("-g") + 1] == "12"        # 25 frames a second, a fragment every 12
    assert "frag_keyframe+empty_moov+default_base_moof" in command
    assert "zerolatency" in command and "-crf" not in command
    nvidia = tv.h264_command("ffmpeg", "h264_nvenc", 1920, 1080)
    assert "h264_nvenc" in nvidia and "ll" in nvidia       # the card's encoder, tuned for low latency
    assert nvidia[nvidia.index("-b:v") + 1] == tv.TV_VIDEO_BITRATE


def test_encoder_is_tried_before_it_is_chosen(monkeypatch):
    """ffmpeg lists NVENC without a card behind it: one black frame tells the truth."""
    listing = " V....D libx264     libx264 H.264 / AVC\n V....D h264_nvenc  NVIDIA NVENC H.264\n"
    runs: list[list[str]] = []

    def fake_run(command, **kwargs):
        runs.append(command)
        if "-encoders" in command:
            return subprocess.CompletedProcess(command, 0, stdout=listing, stderr="")
        failed = 1 if "h264_nvenc" in command else 0
        return subprocess.CompletedProcess(command, failed, stdout="", stderr="")

    monkeypatch.setattr(tv.subprocess, "run", fake_run)
    tv._ENCODER_CACHE.clear()
    assert tv.ffmpeg_encoder("/usr/bin/ffmpeg") == "libx264"
    assert any("h264_nvenc" in run for run in runs)         # the card was tried first
    assert any("color=black" in arg for run in runs for arg in run)   # with a frame, not by name
    assert tv.ffmpeg_encoder(None) is None


def test_h264_stream_makes_a_fragmented_mp4():
    ffmpeg = tv.find_ffmpeg()
    if not ffmpeg or not tv.ffmpeg_encoder(ffmpeg):
        pytest.skip("ffmpeg is not installed")
    stream = tv.H264Stream(capture=lambda: (_png(), 64, 32), width=1280, fps=10, ffmpeg=ffmpeg)
    assert stream.available and stream.encoder
    source = stream.open()
    try:
        data = b""
        deadline = time.monotonic() + 10
        while len(data) < 4096 and time.monotonic() < deadline:
            chunk = source.read(4096)
            if not chunk:
                break
            data += chunk
    finally:
        stream.close()
    assert data[4:8] == b"ftyp" and b"moof" in data and b"mdat" in data
    assert stream.frames >= 1 and stream.status()["height"] == 32
    assert stream._process is None and stream.clients == 0   # nobody watches: ffmpeg is gone


# --------------------------------------------------------------------------- #
# The bridge: page, stream, keys, voice
# --------------------------------------------------------------------------- #
@pytest.fixture
def bridge():
    bridge = voicebridge.Bridge(port=0).start()
    yield bridge
    bridge.stop()


def _get(url, timeout=10, limit=None):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.status, response.read(limit) if limit else response.read()


def _raw_headers(url, timeout=10):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.status, response.read(200), dict(response.headers)


def test_bridge_serves_the_tv_page_and_state(bridge):
    status, body = _get(f"{bridge.url}/tv")
    assert status == 200 and "Archicad на телевизоре" in body.decode()
    state = json.loads(_get(f"{bridge.url}/tv/state")[1])
    assert state["stream"] is False and state["remoteKeys"] == 0


def test_bridge_streams_jpeg_frames(bridge):
    stream = tv.TVStream(fps=10, width=64, capture=lambda: (_png(), 64, 32)).start()
    bridge.attach_stream(stream)
    try:
        status, body = _get(f"{bridge.url}/stream.mjpg", limit=4096)  # the stream never ends
    finally:
        stream.stop()
        bridge.attach_stream(None)
    assert status == 200
    assert b"--archicadframe" in body and b"\xff\xd8" in body  # a JPEG inside the multipart
    assert b"Content-Type: image/jpeg" in body


def test_bridge_refuses_the_stream_when_it_is_not_running(bridge):
    with pytest.raises(urllib.error.HTTPError) as caught:
        _get(f"{bridge.url}/stream.mjpg")
    assert caught.value.code == 409


def test_bridge_streams_h264_when_ffmpeg_is_there(bridge):
    ffmpeg = tv.find_ffmpeg()
    if not ffmpeg or not tv.ffmpeg_encoder(ffmpeg):
        pytest.skip("ffmpeg is not installed")
    video = tv.H264Stream(capture=lambda: (_png(), 64, 32), width=1280, ffmpeg=ffmpeg)
    bridge.attach_h264(video)
    try:
        status, body = _get(f"{bridge.url}/stream.mp4", timeout=30, limit=1024)   # never ends
        state = json.loads(_get(f"{bridge.url}/tv/state")[1])
    finally:
        bridge.attach_h264(None)
    assert status == 200 and body[4:8] == b"ftyp"
    assert state["video"]["encoder"] == video.encoder and state["stream"] is False


def test_bridge_says_plainly_that_there_is_no_h264(bridge, monkeypatch):
    monkeypatch.setenv(tv.FFMPEG_ENV, "/nonexistent/ffmpeg")
    video = tv.H264Stream(capture=lambda: (_png(), 64, 32))
    assert video.available is False and video.status()["encoder"] is None
    bridge.attach_h264(video)
    try:
        with pytest.raises(urllib.error.HTTPError) as caught:
            _get(f"{bridge.url}/stream.mp4")
    finally:
        bridge.attach_h264(None)
    assert caught.value.code == 409
    assert b"H.264 is not available" in caught.value.read()


def test_the_tv_page_may_feed_its_video_from_a_media_source(bridge):
    _, _, headers = _raw_headers(f"{bridge.url}/tv")
    assert "media-src 'self' blob:" in headers["Content-Security-Policy"]


def test_bridge_takes_remote_keys_and_voice(bridge):
    with pytest.raises(urllib.error.HTTPError) as caught:  # GET is not the remote
        _get(f"{bridge.url}/tv/key")
    assert caught.value.code == 404
    request = urllib.request.Request(
        f"{bridge.url}/tv/key", data=json.dumps({"key": "ArrowRight"}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=5) as response:
        assert json.loads(response.read())["key"] == "ArrowRight"
    assert bridge.next_remote_key()["key"] == "ArrowRight"
    assert bridge.next_remote_key() is None

    request = urllib.request.Request(
        f"{bridge.url}/tv/voice", data=json.dumps({"text": "покажи план второго этажа"}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=5) as response:
        assert json.loads(response.read())["ok"] is True
    assert bridge.next_transcript(timeout=1) == "покажи план второго этажа"


# --------------------------------------------------------------------------- #
# Tools
# --------------------------------------------------------------------------- #
def test_tv_tools_are_registered():
    names = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
    assert {"archicad_tv_status", "archicad_tv_stream", "archicad_tv_project",
            "archicad_tv_remote"} <= names


def test_tv_status_reports_the_address_and_the_remote(archicad, monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_VOICE_PORT", "8766")
    monkeypatch.setattr(server, "_arp_table", lambda: ARP_WINDOWS)
    monkeypatch.setenv("ARCHICAD_MCP_TV_MAC", "58:5E:2F")
    data = call("archicad_tv_status")
    assert data["tv"]["ip"] == "192.168.1.10"
    assert data["mac"] == "58:5E:2F"
    assert data["lanAddresses"]
    assert any(url.endswith(":8766/tv") for url in data["bridge"]["tvUrls"])
    assert {entry["action"] for entry in data["remoteKeys"]} >= {"next", "previous", "voice"}
    assert "Откройте на телевизоре" in data["hint"]


def test_tv_stream_starts_and_stops_the_picture(archicad, monkeypatch):
    real_stream = tv.TVStream  # captured before the patch: server.tv_module is the tv module
    monkeypatch.setattr(server.tv_module, "TVStream",
                        lambda fps=2.0, quality=70, width=1280, capture=None:
                        real_stream(fps=fps, quality=quality, width=width,
                                    capture=lambda: (_png(), 64, 32)))
    started = call("archicad_tv_stream", {"fps": 4, "quality": 60})
    assert started["stream"] == "running"
    assert started["settings"] == {"fps": 4, "quality": 60, "width": 1280}
    assert any(url.endswith("/tv") for url in started["urls"])
    assert voice._bridge is not None and voice._bridge.stream() is not None
    stopped = call("archicad_tv_stream", {"action": "stop"})
    assert stopped["stream"] == "stopped"
    assert voice._bridge.stream() is None
    voice.stop_bridge()
    assert "Unknown action" in call("archicad_tv_stream", {"action": "pause"})["error"]


def test_tv_project_switches_the_display_and_can_open_the_panel(monkeypatch):
    monkeypatch.setattr(server.tv_module.os, "name", "nt")
    monkeypatch.setattr(server.tv_module, "_run",
                        lambda command, timeout=15.0: (True, ""))
    data = call("archicad_tv_project", {"mode": "extend", "open_panel": True})
    assert data["ok"] and data["command"] == "DisplaySwitch.exe /extend"
    assert data["connectPanel"]["ok"] and "Screen Cast" in data["connectPanel"]["note"]
    bad = call("archicad_tv_project", {"mode": "both"})
    assert "Unknown display mode" in bad["error"]


def test_tv_remote_executes_navigation_and_never_writes(archicad, calls):
    data = call("archicad_tv_remote", {"key": "ArrowRight"})
    assert data["action"] == "next" and data["executed"]["menuAction"] == 20743
    assert data["answer"] == "Следующий лист"
    sent = [call["parameters"]["addOnCommandParameters"]["appCommandId"]["commandId"]
            for call in calls if call.get("parameters", {}).get("addOnCommandParameters")]
    assert 20743 in sent
    assert call("archicad_tv_remote", {"key": "KeyA"})["action"] == "unknown"


def test_tv_remote_turns_a_spoken_request_into_a_plan(archicad, monkeypatch):
    monkeypatch.setattr(server.voice_module, "listen",
                        lambda timeout_s=30.0: {"text": "покажи список дверей"})
    data = call("archicad_tv_remote", {"key": "Enter"})
    assert data["action"] == "voice"
    assert data["transcript"] == "покажи список дверей"
    assert data["plan"]["name"] == "archicad_list_elements"
    assert "да" in data["note"]  # the agent confirms; the remote never writes


def test_router_sends_tv_requests_to_the_tv_tools():
    assert router.route("выведи Archicad на телевизор")["name"] == "archicad_tv_stream"
    assert router.route("какой ip у телевизора")["name"] == "archicad_tv_status"
    assert router.route("пульт не работает")["name"] == "archicad_tv_remote"
    assert router.route("дублировать экран на второй экран")["name"] in {
        "archicad_tv_project", "archicad_tv_stream"}
    assert router.route("сделай красиво")["path"] == "clarify"
