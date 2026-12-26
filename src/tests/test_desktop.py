"""Desktop tools: coordinate mapping, safety defaults and backend calls.

The real backend needs a display, PyAutoGUI and mss, so these tests inject a fake
that records what it was asked to do. The image pipeline itself is exercised with
real Pillow images because that is where Retina scaling goes wrong.
"""

from __future__ import annotations

import base64
import json

import pytest
from PIL import Image

from archicad_mcp_hub import desktop, server

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class FakeDesktop:
    """Records calls instead of touching a real screen."""

    name = "fake"

    def __init__(self, screen=(1920, 1080), image=(960, 540), cursor=(400, 300)):
        self.screen = screen
        self.image = image
        self._cursor = cursor
        self.calls: list[tuple] = []
        self.fail = None

    def screen_size(self):
        return self.screen

    def cursor_position(self):
        return self._cursor

    def screenshot(self, region=None, max_edge=None):
        if region:
            return PNG_1X1, region[2], region[3]
        return PNG_1X1, self.image[0], self.image[1]

    def move(self, x, y):
        self.calls.append(("move", x, y))
        self._cursor = (x, y)

    def click(self, x, y, button="left", clicks=1):
        self.calls.append(("click", x, y, button, clicks))
        self._cursor = (x, y)

    def drag(self, x1, y1, x2, y2, button="left"):
        self.calls.append(("drag", x1, y1, x2, y2, button))

    def scroll(self, x, y, dx=0, dy=0):
        self.calls.append(("scroll", x, y, dx, dy))

    def type_text(self, text):
        self.calls.append(("type", text))

    def hotkey(self, keys):
        self.calls.append(("hotkey", tuple(keys)))


@pytest.fixture
def fake_desktop(monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_DESKTOP", "1")
    monkeypatch.setattr(server, "_policy", None)
    fake = FakeDesktop()
    desktop.set_backend(fake)
    desktop.reset_last_shot()
    yield fake
    desktop.reset_backend()
    desktop.reset_last_shot()


def call(name, arguments=None):
    import asyncio
    try:
        return asyncio.run(server.mcp.call_tool(name, arguments or {}))
    except Exception as exc:  # mcp 2.x raises instead of returning an error result
        class _Err:
            is_error = True
            structured_content = None

            def __init__(self, text):
                self.content = [type("C", (), {"text": text})()]
        return _Err(str(exc))


def text_of(result):
    return result.content[0].text if result.content else ""


# --------------------------------------------------------------------------- #
# Defaults
# --------------------------------------------------------------------------- #
def test_desktop_is_off_unless_switched_on(monkeypatch):
    monkeypatch.delenv("ARCHICAD_MCP_DESKTOP", raising=False)
    desktop.reset_backend()
    payload = json.loads(text_of(call("desktop_status")))
    assert payload["enabled"] is False
    assert "ARCHICAD_MCP_DESKTOP=1" in payload["hint"]


def test_disabled_desktop_refuses_to_click(monkeypatch):
    monkeypatch.delenv("ARCHICAD_MCP_DESKTOP", raising=False)
    desktop.reset_backend()
    result = call("desktop_click", {"x": 10, "y": 10, "confirm": True})
    assert result.is_error is True
    assert "ARCHICAD_MCP_DESKTOP=1" in text_of(result)


def test_status_reports_the_backend_once_enabled(fake_desktop):
    payload = json.loads(text_of(call("desktop_status")))
    assert payload["enabled"] is True
    assert payload["ready"] is True
    assert payload["screen"] == {"width": 1920, "height": 1080}
    assert payload["cursor"] == {"x": 400, "y": 300}


# --------------------------------------------------------------------------- #
# Screenshot
# --------------------------------------------------------------------------- #
def test_screenshot_returns_an_image_and_its_geometry(fake_desktop):
    result = call("desktop_screenshot")
    types = [type(part).__name__ for part in result.content]
    assert types == ["ImageContent", "TextContent"]
    assert result.content[0].mime_type == "image/png"
    description = json.loads(result.content[1].text)
    assert description["image"] == {"width": 960, "height": 540}
    assert description["scale"] == {"x": 2.0, "y": 2.0}


def test_screenshot_can_be_cropped_and_reports_the_offset(fake_desktop):
    result = call("desktop_screenshot", {"region": [100, 200, 400, 300]})
    description = json.loads(result.content[1].text)
    assert description["regionOffset"] == {"left": 100, "top": 200}
    assert description["image"] == {"width": 400, "height": 300}


def test_capture_is_scaled_for_retina_and_for_context():
    """A 2x capture must be shrunk to the logical screen, then to the edge limit."""
    raw = Image.new("RGB", (3840, 2160))
    fitted = desktop.fit_capture(raw, 1920, 1080, max_edge=1600)
    assert fitted.size == (1600, 900)


def test_capture_is_not_upscaled_when_it_already_matches():
    raw = Image.new("RGB", (1920, 1080))
    fitted = desktop.fit_capture(raw, 1920, 1080, max_edge=0)
    assert fitted.size == (1920, 1080)


def test_capture_of_a_window_is_not_stretched():
    """A cropped capture must not be resized to the whole screen."""
    raw = Image.new("RGB", (400, 300))
    fitted = desktop.fit_capture(raw, 1920, 1080, max_edge=1600, align_to_screen=False)
    assert fitted.size == (400, 300)


# --------------------------------------------------------------------------- #
# Coordinate mapping
# --------------------------------------------------------------------------- #
def test_click_maps_image_coordinates_to_screen(fake_desktop):
    call("desktop_screenshot")
    payload = json.loads(text_of(call("desktop_click", {"x": 100, "y": 50, "confirm": True})))
    assert payload["ok"] is True
    assert fake_desktop.calls[-1] == ("click", 200, 100, "left", 1)


def test_click_accepts_screen_coordinates(fake_desktop):
    payload = json.loads(text_of(call("desktop_click", {
        "x": 640, "y": 360, "space": "screen", "confirm": True})))
    assert payload["ok"] is True
    assert fake_desktop.calls[-1] == ("click", 640, 360, "left", 1)


def test_click_in_a_cropped_screenshot_accounts_for_the_offset(fake_desktop):
    call("desktop_screenshot", {"region": [100, 200, 400, 300]})
    payload = json.loads(text_of(call("desktop_click", {"x": 10, "y": 20, "confirm": True})))
    assert payload["ok"] is True
    assert fake_desktop.calls[-1] == ("click", 110, 220, "left", 1)


def test_click_without_a_screenshot_explains_what_to_do(fake_desktop):
    result = call("desktop_click", {"x": 10, "y": 20, "confirm": True})
    assert result.is_error is True
    assert "desktop_screenshot" in text_of(result)


def test_click_outside_the_screen_is_refused(fake_desktop):
    call("desktop_screenshot")
    result = call("desktop_click", {"x": 99999, "y": 0, "confirm": True})
    assert result.is_error is True
    assert "outside the screen" in text_of(result)


def test_geometry_math():
    geometry = desktop.Geometry(1920, 1080, 960, 540)
    assert geometry.scale_x == 2.0 and geometry.scale_y == 2.0
    assert geometry.to_screen(10, 10) == (20, 20)
    cropped = desktop.Geometry(400, 300, 400, 300, offset_x=100, offset_y=200)
    assert cropped.to_screen(0, 0) == (100, 200)


# --------------------------------------------------------------------------- #
# Safety
# --------------------------------------------------------------------------- #
def test_click_needs_confirmation(fake_desktop):
    call("desktop_screenshot")
    result = call("desktop_click", {"x": 100, "y": 100})
    assert result.is_error is True
    assert "confirm=true" in text_of(result)
    assert fake_desktop.calls == []


def test_screenshot_is_allowed_without_confirmation(fake_desktop):
    result = call("desktop_screenshot")
    assert result.is_error is False


def test_read_only_mode_blocks_input_but_not_capture(fake_desktop, monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_MODE", "read-only")
    monkeypatch.setattr(server, "_policy", None)
    assert call("desktop_screenshot").is_error is False
    result = call("desktop_click", {"x": 10, "y": 10, "confirm": True})
    assert result.is_error is True
    assert "read-only" in text_of(result)
    assert fake_desktop.calls == []


def test_panic_corner_stops_every_action(fake_desktop):
    fake_desktop._cursor = (0, 0)
    # space="screen" bypasses the screenshot lookup, so the corner check is what fires.
    result = call("desktop_click", {"x": 10, "y": 10, "space": "screen", "confirm": True})
    assert result.is_error is True
    assert "emergency stop" in text_of(result)
    assert fake_desktop.calls == []


def test_panic_corner_can_be_switched_off(fake_desktop, monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_DESKTOP_FAILSAFE", "0")
    fake_desktop._cursor = (0, 0)
    call("desktop_screenshot")
    payload = json.loads(text_of(call("desktop_click", {"x": 10, "y": 10, "confirm": True})))
    assert payload["ok"] is True


def test_bad_button_and_click_count_are_rejected(fake_desktop):
    call("desktop_screenshot")
    assert call("desktop_click", {"x": 1, "y": 1, "button": "thumb", "confirm": True}).is_error
    assert call("desktop_click", {"x": 1, "y": 1, "clicks": 9, "confirm": True}).is_error
    assert fake_desktop.calls == []


# --------------------------------------------------------------------------- #
# Other input
# --------------------------------------------------------------------------- #
def test_move_drag_scroll_and_keys(fake_desktop):
    call("desktop_screenshot")
    call("desktop_mouse_move", {"x": 10, "y": 10, "confirm": True})
    call("desktop_drag", {"x1": 10, "y1": 10, "x2": 40, "y2": 40, "confirm": True})
    call("desktop_scroll", {"x": 10, "y": 10, "dy": -2, "confirm": True})
    call("desktop_type_text", {"text": "hello", "confirm": True})
    call("desktop_hotkey", {"keys": ["ctrl", "s"], "confirm": True})
    assert [c[0] for c in fake_desktop.calls] == ["move", "drag", "scroll", "type", "hotkey"]
    assert fake_desktop.calls[1] == ("drag", 20, 20, 80, 80, "left")
    assert fake_desktop.calls[2] == ("scroll", 20, 20, 0, -2)
    assert fake_desktop.calls[4] == ("hotkey", ("ctrl", "s"))


def test_cursor_position_is_a_read(fake_desktop):
    payload = json.loads(text_of(call("desktop_cursor_position")))
    assert payload == {"x": 400, "y": 300, "screen": {"width": 1920, "height": 1080}}


def test_empty_text_is_rejected(fake_desktop):
    assert call("desktop_type_text", {"text": "", "confirm": True}).is_error
    assert fake_desktop.calls == []


def test_desktop_actions_are_journalled(fake_desktop):
    call("desktop_screenshot")
    call("desktop_click", {"x": 10, "y": 10, "confirm": True})
    history = json.loads(text_of(call("archicad_history", {"limit": 10})))
    commands = [entry["command"] for entry in history["entries"]]
    assert "desktop:click" in commands
    assert "desktop:screenshot" in commands


def test_tools_are_registered():
    import asyncio
    names = [tool.name for tool in asyncio.run(server.mcp.list_tools())]
    for expected in ("desktop_status", "desktop_screenshot", "desktop_click",
                     "desktop_mouse_move", "desktop_drag", "desktop_scroll",
                     "desktop_type_text", "desktop_hotkey", "desktop_cursor_position"):
        assert expected in names
