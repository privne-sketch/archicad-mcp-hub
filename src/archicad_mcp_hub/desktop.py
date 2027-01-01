"""Desktop access: see the screen, move the mouse, type.

Archicad has an API for the model, but not for its dialogs, palettes, toolbars and
file pickers. When a modal dialog blocks a command, or a setting exists only in the
UI, the agent needs eyes and hands on the desktop. This module provides them.

Two things matter more than the rest and are handled here explicitly:

**Coordinates.** A screenshot and the mouse do not necessarily share a coordinate
space. On a Retina display the capture is 2x the size of the space the mouse uses,
so a click at image pixel (500, 300) lands in the wrong place unless the mapping is
applied. Every screenshot therefore reports the image size and the scale to screen
space, and the mouse tools accept coordinates in the space of the screenshot they
follow by default.

**Opt-in.** Looking at a screen and clicking it is far more invasive than anything
the Archicad tools do, so desktop tools stay off until ``ARCHICAD_MCP_DESKTOP=1``.
``desktop_status`` always answers, and says exactly why the rest is unavailable.

The implementation is optional: install ``archicad-mcp-hub[desktop]`` for
PyAutoGUI + mss + Pillow. Without them the tools return a clear message instead of
failing at import time, so the Archicad-only installation stays small.
"""

from __future__ import annotations

import io
import json
import os
import platform
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

PANIC_MARGIN = 3


class DesktopError(RuntimeError):
    """Desktop access is unavailable, disabled or refused."""


@dataclass
class Geometry:
    """Mapping between a screenshot and the mouse coordinate space."""

    screen_width: int
    screen_height: int
    image_width: int
    image_height: int
    offset_x: int = 0
    offset_y: int = 0

    @property
    def scale_x(self) -> float:
        return self.screen_width / max(1, self.image_width)

    @property
    def scale_y(self) -> float:
        return self.screen_height / max(1, self.image_height)

    def to_screen(self, x: float, y: float) -> tuple[int, int]:
        """Image pixel -> screen pixel, including the offset of a cropped capture."""
        return (int(round(x * self.scale_x)) + self.offset_x,
                int(round(y * self.scale_y)) + self.offset_y)

    def to_dict(self) -> dict:
        return {
            "screen": {"width": self.screen_width, "height": self.screen_height},
            "image": {"width": self.image_width, "height": self.image_height},
            "scale": {"x": round(self.scale_x, 4), "y": round(self.scale_y, 4)},
            "offset": {"x": self.offset_x, "y": self.offset_y},
        }


class DesktopBackend(Protocol):
    """What a desktop backend must be able to do."""

    name: str

    def screen_size(self) -> tuple[int, int]: ...
    def cursor_position(self) -> tuple[int, int]: ...
    def screenshot(self, region: tuple[int, int, int, int] | None = None,
                   max_edge: int | None = None) -> tuple[bytes, int, int]: ...
    def screenshot_image(self, region: tuple[int, int, int, int] | None = None,
                         max_edge: int | None = None) -> Any: ...
    def move(self, x: int, y: int) -> None: ...
    def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> None: ...
    def drag(self, x1: int, y1: int, x2: int, y2: int, button: str = "left") -> None: ...
    def scroll(self, x: int, y: int, dx: int = 0, dy: int = 0) -> None: ...
    def type_text(self, text: str) -> None: ...
    def hotkey(self, keys: list[str]) -> None: ...


def fit_capture(image, screen_width: int, screen_height: int, max_edge: int | None = 1600,
                align_to_screen: bool = True):
    """Scale a raw capture to the space the mouse uses, then to the context budget.

    Two separate problems are solved here:

    1. **DPI.** On a Retina display the capture is 2x the logical screen size, while
       the mouse works in logical points. The image is resized to the logical size so
       a pixel in the picture is the same place the pointer goes. Only an upscale
       capture is resized, and only when the aspect ratios agree — otherwise the
       capture is something else (a window, a rotated monitor) and is left alone.
    2. **Context.** A 4K screenshot is far more pixels than a vision model needs, and
       the base64 payload would crowd the context window. The longest side is capped
       at ``max_edge``.

    Returns the image; the caller reports its final size so coordinates can be mapped.
    """
    from PIL import Image

    if align_to_screen and image.width > 0 and image.height > 0:
        ratio_raw = image.width / image.height
        ratio_logical = screen_width / max(1, screen_height)
        if (image.width >= screen_width and image.height >= screen_height
                and abs(ratio_raw - ratio_logical) < 0.02
                and (image.width != screen_width or image.height != screen_height)):
            image = image.resize((screen_width, screen_height), Image.LANCZOS)

    if max_edge and max_edge > 0:
        scale = min(max_edge / image.width, max_edge / image.height, 1.0)
        if scale < 1.0:
            image = image.resize(
                (max(1, int(image.width * scale)), max(1, int(image.height * scale))),
                Image.LANCZOS,
            )
    return image


# --------------------------------------------------------------------------- #
# Real backend: PyAutoGUI for input and logical size, mss for capture
# --------------------------------------------------------------------------- #
class PyAutoGUIDesktop:
    """Desktop control through PyAutoGUI, capture through mss when available."""

    name = "pyautogui"

    def __init__(self) -> None:
        try:
            import pyautogui  # noqa: F401
        except Exception as exc:  # headless Linux, missing X11, missing display
            raise DesktopError(
                f"PyAutoGUI is installed but cannot reach a display ({exc}). "
                "Desktop control needs a graphical session."
            ) from exc
        self._pyautogui = pyautogui
        # PyAutoGUI's own failsafe triggers on the top-left corner only; the
        # explicit check in this module covers all four corners.
        pyautogui.FAILSAFE = False
        pyautogui.PAUSE = 0.02

    # -- geometry -------------------------------------------------------
    def screen_size(self) -> tuple[int, int]:
        size = self._pyautogui.size()
        return int(size.width), int(size.height)

    def cursor_position(self) -> tuple[int, int]:
        position = self._pyautogui.position()
        return int(position.x), int(position.y)

    # -- capture --------------------------------------------------------
    def screenshot(self, region=None, max_edge=None) -> tuple[bytes, int, int]:
        image = self.screenshot_image(region, max_edge)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG", optimize=True)
        return buffer.getvalue(), image.width, image.height

    def screenshot_image(self, region=None, max_edge=None):
        """The screen as a Pillow image - no PNG in between, for the stream that needs many frames."""
        from PIL import Image

        try:
            import mss
        except ImportError:
            mss = None

        if mss is not None:
            with mss.mss() as sct:
                monitors = sct.monitors
                target = monitors[0]
                if region:
                    left, top, width, height = region
                    target = {"left": target["left"] + left, "top": target["top"] + top,
                              "width": width, "height": height}
                raw = sct.grab(target)
                image = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        else:  # fall back to PyAutoGUI's own capture
            box = None if not region else (region[0], region[1],
                                           region[0] + region[2], region[1] + region[3])
            image = self._pyautogui.screenshot(region=box)
            image = image.convert("RGB")

        logical_width, logical_height = self.screen_size()
        return fit_capture(image, logical_width, logical_height, max_edge=max_edge,
                           align_to_screen=not region)

    # -- input ----------------------------------------------------------
    def move(self, x: int, y: int) -> None:
        self._pyautogui.moveTo(int(x), int(y), duration=0.15)

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> None:
        self._pyautogui.click(int(x), int(y), button=button, clicks=max(1, int(clicks)),
                              interval=0.08)

    def drag(self, x1: int, y1: int, x2: int, y2: int, button: str = "left") -> None:
        duration = 0.35
        self._pyautogui.moveTo(int(x1), int(y1), duration=0.1)
        self._pyautogui.mouseDown(button=button)
        try:
            self._pyautogui.moveTo(int(x2), int(y2), duration=duration)
        finally:
            self._pyautogui.mouseUp(button=button)

    def scroll(self, x: int, y: int, dx: int = 0, dy: int = 0) -> None:
        self._pyautogui.moveTo(int(x), int(y), duration=0.1)
        if dy:
            self._pyautogui.scroll(int(dy))
        if dx:
            self._pyautogui.hscroll(int(dx))

    def type_text(self, text: str) -> None:
        self._pyautogui.write(text, interval=0.02)

    def hotkey(self, keys: list[str]) -> None:
        self._pyautogui.hotkey(*keys)


# --------------------------------------------------------------------------- #
# Backend selection
# --------------------------------------------------------------------------- #
def _extra_installed() -> bool:
    try:
        import pyautogui  # noqa: F401
        return True
    except Exception:
        return False


def desktop_enabled() -> bool:
    """Desktop control is opt-in; it is off unless explicitly switched on."""
    return os.environ.get("ARCHICAD_MCP_DESKTOP", "").strip().lower() in ("1", "true", "yes", "on")


def failsafe_enabled() -> bool:
    """The panic corner is on by default and can be switched off."""
    return os.environ.get("ARCHICAD_MCP_DESKTOP_FAILSAFE", "1").strip().lower() not in (
        "0", "false", "no", "off",
    )


_backend: PyAutoGUIDesktop | None = None
_backend_error: str | None = None


def get_backend() -> PyAutoGUIDesktop:
    global _backend, _backend_error
    if _backend is not None:
        return _backend
    if not desktop_enabled():
        raise DesktopError(
            "Desktop control is off. Set ARCHICAD_MCP_DESKTOP=1 in the server environment "
            "to let the agent see the screen and use the mouse."
        )
    if not _extra_installed():
        raise DesktopError(
            "Desktop support is not installed. Run: pip install 'archicad-mcp-hub[desktop]' "
            "(PyAutoGUI, mss and Pillow), then restart the client."
        )
    if _backend_error:
        raise DesktopError(_backend_error)
    try:
        _backend = PyAutoGUIDesktop()
        return _backend
    except DesktopError as exc:
        _backend_error = str(exc)
        raise


def set_backend(backend: Any) -> None:
    """Inject a backend (used by tests and by embedders)."""
    global _backend, _backend_error
    _backend = backend
    _backend_error = None


def reset_backend() -> None:
    global _backend, _backend_error
    _backend = None
    _backend_error = None


# --------------------------------------------------------------------------- #
# Screenshot bookkeeping
# --------------------------------------------------------------------------- #
@dataclass
class _LastShot:
    geometry: Geometry
    timestamp: float
    meta: dict = field(default_factory=dict)


_last_shot: _LastShot | None = None


def remember_shot(geometry: Geometry, meta: dict | None = None) -> None:
    global _last_shot
    _last_shot = _LastShot(geometry=geometry, timestamp=time.time(), meta=meta or {})


def last_shot() -> _LastShot | None:
    return _last_shot


def reset_last_shot() -> None:
    """Forget the last screenshot, so image coordinates no longer resolve."""
    global _last_shot
    _last_shot = None


def resolve_coordinates(x: float, y: float, space: str = "image") -> tuple[int, int]:
    """Map a point from the space the model saw to the space the mouse uses.

    ``space="image"`` (default) interprets the point in the last screenshot, which
    is what a vision model actually looked at. ``space="screen"`` passes it through.
    """
    backend = get_backend()
    width, height = backend.screen_size()
    if space == "screen":
        point = (int(round(x)), int(round(y)))
    elif space == "image":
        shot = _last_shot
        if shot is None:
            raise DesktopError(
                "No screenshot has been taken yet, so image coordinates cannot be mapped. "
                "Call desktop_screenshot first, or pass space='screen'."
            )
        point = shot.geometry.to_screen(x, y)
    else:
        raise DesktopError(f"Unknown coordinate space '{space}'. Use 'image' or 'screen'.")

    point_x, point_y = point
    if not (0 <= point_x < width and 0 <= point_y < height):
        raise DesktopError(
            f"Point ({point_x}, {point_y}) is outside the screen ({width}x{height}). "
            "Take a fresh screenshot and use coordinates inside it."
        )
    return point_x, point_y


def check_failsafe(backend: PyAutoGUIDesktop | None = None) -> None:
    """Refuse to act while the pointer sits in a screen corner.

    This gives the user a physical emergency stop that works even when the agent is
    mid-sequence: throwing the mouse into a corner aborts the next action.
    """
    if not failsafe_enabled():
        return
    backend = backend or get_backend()
    x, y = backend.cursor_position()
    width, height = backend.screen_size()
    margin = PANIC_MARGIN
    in_corner = (x <= margin or y <= margin or x >= width - 1 - margin or y >= height - 1 - margin)
    if in_corner:
        raise DesktopError(
            f"The pointer is in a corner of the screen ({x}, {y}) — that is the emergency stop. "
            "The action was refused. Move the mouse away from the corner and ask again."
        )


def status() -> dict:
    """Everything the model needs to know before it tries to use the desktop."""
    payload: dict[str, Any] = {
        "enabled": desktop_enabled(),
        "extraInstalled": _extra_installed(),
        "platform": f"{platform.system()} {platform.release()}",
        "python": sys.version.split()[0],
        "coordinateSpace": "screenshot space by default; see scale in every screenshot",
        "panicCorner": "move the pointer to any screen corner to abort the next action"
        if failsafe_enabled() else "off",
    }
    if not desktop_enabled():
        payload["hint"] = "Set ARCHICAD_MCP_DESKTOP=1 to enable screen capture and mouse control."
        return payload
    try:
        backend = get_backend()
        width, height = backend.screen_size()
        cursor = backend.cursor_position()
        payload["backend"] = backend.name
        payload["screen"] = {"width": width, "height": height}
        payload["cursor"] = {"x": cursor[0], "y": cursor[1]}
        payload["ready"] = True
    except DesktopError as exc:
        payload["ready"] = False
        payload["error"] = str(exc)
        payload["hint"] = ("Run: pip install 'archicad-mcp-hub[desktop]' and make sure a "
                          "graphical session is available.") if "not installed" in str(exc) else str(exc)
    return payload


def screenshot_payload(max_edge: int = 1600, region: list[int] | None = None) -> tuple[bytes, str]:
    """Capture the screen and return PNG bytes plus a JSON description."""
    backend = get_backend()
    check_failsafe(backend)
    box = None
    if region:
        if len(region) != 4:
            raise DesktopError("region must be [left, top, width, height].")
        box = (int(region[0]), int(region[1]), int(region[2]), int(region[3]))
    png, image_width, image_height = backend.screenshot(box, max_edge)

    width, height = backend.screen_size()
    if box:
        # A cropped capture maps to its own sub-rectangle of the screen.
        geometry = Geometry(box[2], box[3], image_width, image_height,
                            offset_x=box[0], offset_y=box[1])
    else:
        geometry = Geometry(width, height, image_width, image_height)
    offset = {"left": geometry.offset_x, "top": geometry.offset_y}
    remember_shot(geometry, {"offset": offset})

    description = {
        "image": {"width": image_width, "height": image_height},
        "screen": {"width": width, "height": height},
        "scale": {"x": round(geometry.scale_x, 4), "y": round(geometry.scale_y, 4)},
        "regionOffset": offset,
        "cursor": dict(zip(("x", "y"), backend.cursor_position(), strict=True)),
        "note": ("Mouse tools take coordinates in this image by default. "
                 "Multiply by scale only if you pass space='screen'."),
    }
    return png, json.dumps(description, ensure_ascii=False)


def screenshot_image(max_edge: int = 1920):
    """The whole screen as a Pillow image, scaled to ``max_edge`` - the television's frames.

    PNG costs a tenth of a second per frame; a stream that wants twenty-five of them a second
    reads the picture directly instead.
    """
    backend = get_backend()
    check_failsafe(backend)
    return backend.screenshot_image(None, max_edge)


# Re-exported for tools that need the raw mapping without a new capture.
__all__ = [
    "DesktopError", "Geometry", "PyAutoGUIDesktop", "DesktopBackend",
    "check_failsafe", "desktop_enabled", "get_backend", "last_shot",
    "remember_shot", "reset_backend", "reset_last_shot", "resolve_coordinates", "screenshot_image",
    "screenshot_payload",
    "set_backend", "status",
]
