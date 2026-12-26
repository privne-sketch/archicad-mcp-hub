"""Diagnostics: what is installed, what is running, what is configured."""

from __future__ import annotations

import importlib.resources
import json
import os
import shutil
import sys

from .archicad import discover
from .catalog import default_catalog
from .setup import CLIENTS, config_path, launch_command


def _check(name: str, ok: bool, detail: str, level: str = "ok") -> dict:
    return {"check": name, "status": "ok" if ok else level, "detail": detail}


def run() -> dict:
    results: list[dict] = []

    results.append(_check(
        "python",
        sys.version_info >= (3, 10),
        f"Python {sys.version.split()[0]} at {sys.executable}",
        "fail",
    ))

    try:
        try:
            from mcp.server.fastmcp import FastMCP  # noqa: F401
        except ImportError:
            from mcp.server.mcpserver import MCPServer as FastMCP  # noqa: F401
        results.append(_check("mcp-sdk", True, "mcp package is importable"))
    except Exception as exc:  # pragma: no cover - depends on environment
        results.append(_check("mcp-sdk", False, f"mcp package missing: {exc}", "fail"))

    try:
        catalog = default_catalog()
        summary = catalog.summary()
        results.append(_check(
            "catalog",
            summary.get("total", 0) > 800,
            f"{summary.get('total')} commands ({summary.get('tapir')} Tapir + "
            f"{summary.get('jsonApi')} JSON API) in {summary.get('groups')} groups",
            "fail",
        ))
        menu = importlib.resources.files("archicad_mcp_hub").joinpath("data/menu.json")
        count = len(json.loads(menu.read_text(encoding="utf-8")))
        results.append(_check("menu-actions", True, f"{count} native menu actions indexed"))
    except Exception as exc:
        results.append(_check("catalog", False, f"Catalogue failed to load: {exc}", "fail"))

    try:
        command = launch_command()
        results.append(_check(
            "launcher",
            True,
            f"{command.command} {' '.join(command.args)}",
        ))
    except Exception as exc:
        results.append(_check("launcher", False, str(exc), "fail"))

    try:
        instances = discover()
        if instances:
            detail = "; ".join(
                f"port {i.port} Archicad {i.version} build {i.build} "
                f"{'Tapir ok' if i.tapir else 'NO TAPIR'} project={i.project_name or '-'}"
                for i in instances
            )
            results.append(_check("archicad", all(i.tapir for i in instances), detail, "warn"))
        else:
            results.append(_check(
                "archicad", False,
                "No Archicad on ports 19723-19744. Start Archicad and open a project.",
                "warn",
            ))
    except Exception as exc:
        results.append(_check("archicad", False, f"Probe failed: {exc}", "warn"))

    try:
        from . import desktop
        state = desktop.status()
        if state.get("ready"):
            results.append(_check("desktop", True, f"Screen {state['screen']['width']}x"
                                  f"{state['screen']['height']}, backend {state['backend']}"))
        elif not state.get("enabled"):
            results.append(_check("desktop", False,
                                  "Off (ARCHICAD_MCP_DESKTOP is unset). Set it to 1 to allow "
                                  "screenshots and mouse control.", "warn"))
        else:
            results.append(_check("desktop", False, state.get("error", "Unavailable"), "warn"))
    except Exception as exc:  # pragma: no cover
        results.append(_check("desktop", False, str(exc), "warn"))

    try:
        from . import plan as plan_module

        backends = plan_module.backends()
        if backends["pdf"] and backends["raster"]:
            results.append(_check("plan-sheets", True, "SVG, PDF and JPG plan sheets ready"))
        else:
            results.append(_check(
                "plan-sheets", False,
                "SVG only. For PDF and JPG sheets: pip install 'archicad-mcp-hub[plan]'",
                "warn",
            ))
    except Exception as exc:  # pragma: no cover
        results.append(_check("plan-sheets", False, str(exc), "warn"))

    try:
        from . import scripts as scripts_module

        counts = scripts_module.counts()
        if counts["total"] < 50:
            results.append(_check("scripts", False,
                                  f"Only {counts['total']} scripts in the index - run "
                                  "scripts/build_tapir_scripts_index.py", "warn"))
        else:
            runner = shutil.which("uv") and "uv" or os.environ.get("ARCHICAD_MCP_SCRIPT_RUNNER")
            detail = (f"{counts['total']} scripts indexed "
                      f"({counts['builtin']} built-in, {counts['marketplace']} marketplace, "
                      f"{counts['community']} community)")
            if runner:
                results.append(_check("scripts", True, detail + f", runner: {runner}"))
            else:
                results.append(_check("scripts", False,
                                      detail + ". uv is not installed, so scripts cannot run",
                                      "warn"))
    except Exception as exc:  # pragma: no cover
        results.append(_check("scripts", False, str(exc), "warn"))

    try:
        from . import voice as voice_module

        state = voice_module.status()
        if not state.get("enabled"):
            results.append(_check("voice", False, "Off (ARCHICAD_MCP_VOICE=0)", "warn"))
        elif state.get("clients"):
            results.append(_check(
                "voice", True,
                f"{state['clients']} browser page(s) connected at {state['bridge']}, "
                f"language {state['lang']}",
            ))
        else:
            results.append(_check(
                "voice", False,
                "No page connected. Run `archicad-hub voice` and open the printed URL "
                "in Chrome or Edge to speak and to hear answers.",
                "warn",
            ))
    except Exception as exc:  # pragma: no cover
        results.append(_check("voice", False, str(exc), "warn"))

    configured = [client for client in CLIENTS if config_path(client).exists()]
    results.append(_check(
        "clients",
        bool(configured),
        "Configured: " + (", ".join(configured) if configured else "none yet — run `archicad-hub setup all`"),
        "warn",
    ))

    failed = [r for r in results if r["status"] == "fail"]
    warnings = [r for r in results if r["status"] == "warn"]
    return {
        "ok": not failed,
        "warnings": len(warnings),
        "results": results,
        "next": "Run `archicad-hub setup all` to register the server with Codex, ChatGPT and Claude."
        if not configured else "Ready: start the server with `archicad-hub`.",
    }
