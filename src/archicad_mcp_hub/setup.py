"""Client configuration.

One MCP server, many front-ends. ``archicad-hub setup codex`` writes the exact
configuration that client expects, into the file that client actually reads, and
keeps a ``.bak`` copy of what was there before.

Codex and the ChatGPT desktop app deserve a note: they share one configuration
(``~/.codex/config.toml``), so setting up Codex is the same operation as setting up
the ChatGPT desktop app. The ChatGPT app also exposes the same servers in
Settings -> MCP servers, where they can be added by hand.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

SERVER_NAME = "archicad"

CLIENTS = ("codex", "chatgpt", "claude", "cursor", "vscode", "windsurf", "gemini")


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


@dataclass
class LaunchCommand:
    command: str
    args: list[str]

    def as_dict(self) -> dict:
        return {"command": self.command, "args": self.args}


def _which(name: str) -> str | None:
    return shutil.which(name)


def launch_command() -> LaunchCommand:
    """How a client should start this server.

    Preference order: an explicit ``ARCHICAD_MCP_COMMAND`` (JSON list), ``uv`` with
    the checkout, then the current interpreter. Absolute paths are used because GUI
    clients inherit a much smaller PATH than a shell.
    """
    override = os.environ.get("ARCHICAD_MCP_COMMAND")
    if override:
        parts = json.loads(override)
        return LaunchCommand(parts[0], parts[1:])

    uv = _which("uv")
    if uv:
        return LaunchCommand(uv, ["run", "--directory", str(repo_root()), "archicad-hub"])

    return LaunchCommand(sys.executable, ["-m", "archicad_mcp_hub"])


# The bridge settings travel with the client config: a server in another country has nobody
# at the keyboard to start the bridge by hand, so it must come up with the MCP server itself.
BRIDGE_KEYS = ("ARCHICAD_MCP_BRIDGE", "ARCHICAD_MCP_VOICE_PORT", "ARCHICAD_MCP_PUBLIC_HOST",
               "ARCHICAD_MCP_BRIDGE_CERT", "ARCHICAD_MCP_BRIDGE_KEY")


def server_env() -> dict:
    env = {
        "ARCHICAD_MCP_MODE": os.environ.get("ARCHICAD_MCP_MODE", "confirm-writes"),
        "ARCHICAD_TIMEOUT": os.environ.get("ARCHICAD_TIMEOUT", "180"),
    }
    if os.environ.get("ARCHICAD_MCP_HOST"):
        env["ARCHICAD_MCP_HOST"] = os.environ["ARCHICAD_MCP_HOST"]
    for key in BRIDGE_KEYS:
        if os.environ.get(key):
            env[key] = os.environ[key]
    return env


# --------------------------------------------------------------------------- #
# Config shapes
# --------------------------------------------------------------------------- #
def stdio_entry(*, include_env: bool = True) -> dict:
    entry = launch_command().as_dict()
    if include_env:
        entry["env"] = server_env()
    return entry


def claude_config() -> dict:
    return {"mcpServers": {SERVER_NAME: stdio_entry()}}


def cursor_config() -> dict:
    return {"mcpServers": {SERVER_NAME: stdio_entry()}}


def vscode_config() -> dict:
    return {"servers": {SERVER_NAME: {"type": "stdio", **stdio_entry()}}}


def windsurf_config() -> dict:
    return {"mcpServers": {SERVER_NAME: stdio_entry()}}


def gemini_config() -> dict:
    return {"mcpServers": {SERVER_NAME: stdio_entry()}}


def codex_toml() -> str:
    entry = launch_command()
    env = server_env()
    lines = [
        f"[mcp_servers.{SERVER_NAME}]",
        f'command = "{entry.command}"',
        "args = [" + ", ".join(json.dumps(a) for a in entry.args) + "]",
        "startup_timeout_sec = 30",
        "tool_timeout_sec = 180",
        "",
        f"[mcp_servers.{SERVER_NAME}.env]",
    ]
    lines += [f"{key} = {json.dumps(value)}" for key, value in env.items()]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# Paths
# --------------------------------------------------------------------------- #
def _appdata() -> Path:
    return Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))


def config_path(client: str) -> Path:
    home = Path.home()
    if client in ("codex", "chatgpt"):
        return home / ".codex" / "config.toml"
    if client == "claude":
        if sys.platform == "darwin":
            return home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
        if sys.platform.startswith("win"):
            return _appdata() / "Claude" / "claude_desktop_config.json"
        return home / ".config" / "Claude" / "claude_desktop_config.json"
    if client == "cursor":
        return home / ".cursor" / "mcp.json"
    if client == "vscode":
        if sys.platform == "darwin":
            return home / "Library" / "Application Support" / "Code" / "User" / "mcp.json"
        return _appdata() / "Code" / "User" / "mcp.json"
    if client == "windsurf":
        return home / ".codeium" / "windsurf" / "mcp_config.json"
    if client == "gemini":
        return home / ".gemini" / "settings.json"
    raise ValueError(f"Unknown client '{client}'")


# --------------------------------------------------------------------------- #
# Writing
# --------------------------------------------------------------------------- #
def _backup(path: Path) -> Path | None:
    if not path.exists():
        return None
    backup = path.with_suffix(path.suffix + ".bak")
    shutil.copy2(path, backup)
    return backup


def _merge_json(path: Path, factory, *, key: str = "mcpServers") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    _backup(path)
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
    fresh = factory()
    data.setdefault(key, {})
    data[key].update(fresh.get(key, {}))
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def install(client: str) -> dict:
    """Write the configuration for one client. Returns a report."""
    if client in ("codex", "chatgpt"):
        path = config_path("codex")
        path.parent.mkdir(parents=True, exist_ok=True)
        _backup(path)
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        block = codex_toml()
        marker = f"[mcp_servers.{SERVER_NAME}]"
        if marker in existing:
            # Replace the previous block for this server, keep everything else.
            start = existing.index(marker)
            end = existing.find("\n[", start + len(marker))
            existing = existing[:start] + block + (existing[end + 1:] if end != -1 else "")
            path.write_text(existing, encoding="utf-8")
        else:
            if existing and not existing.endswith("\n\n"):
                existing = existing.rstrip("\n") + "\n\n"
            path.write_text(existing + block, encoding="utf-8")
        return {
            "client": client,
            "path": str(path),
            "action": "updated" if marker in existing else "created",
            "shared": "Codex CLI, Codex IDE extension and the ChatGPT desktop app read this file",
        }

    if client == "claude":
        path = _merge_json(config_path("claude"), claude_config)
    elif client == "cursor":
        path = _merge_json(config_path("cursor"), cursor_config)
    elif client == "vscode":
        path = _merge_json(config_path("vscode"), vscode_config, key="servers")
    elif client == "windsurf":
        path = _merge_json(config_path("windsurf"), windsurf_config)
    elif client == "gemini":
        path = _merge_json(config_path("gemini"), gemini_config)
    else:
        raise ValueError(f"Unknown client '{client}'")
    return {"client": client, "path": str(path), "action": "written"}


def install_all() -> list[dict]:
    return [install(client) for client in CLIENTS]


def uninstall(client: str) -> dict:
    path = config_path(client)
    if not path.exists():
        return {"client": client, "path": str(path), "action": "absent"}
    backup = _backup(path)
    if client in ("codex", "chatgpt"):
        text = path.read_text(encoding="utf-8")
        marker = f"[mcp_servers.{SERVER_NAME}]"
        if marker in text:
            start = text.index(marker)
            end = text.find("\n[", start + len(marker))
            text = text[:start] + (text[end + 1:] if end != -1 else "")
            path.write_text(text, encoding="utf-8")
    else:
        data = json.loads(path.read_text(encoding="utf-8"))
        for key in ("mcpServers", "servers"):
            if isinstance(data.get(key), dict):
                data[key].pop(SERVER_NAME, None)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"client": client, "path": str(path), "action": "removed", "backup": str(backup) if backup else None}
