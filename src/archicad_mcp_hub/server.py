"""MCP server: one tool surface for everything Archicad can do.

Design
------
Four layers, so a model can go from "what is possible?" to "do it" without
guessing:

1. **Discovery** — ``archicad_status``, ``archicad_search_commands``,
   ``archicad_get_command_schema``. The bundled catalogue covers 921 commands
   (848 Tapir + 73 built-in JSON API) and 1252 native menu actions.
2. **Generic execution** — ``archicad_run_command`` (Tapir), ``archicad_run_api``
   (JSON API), ``archicad_run_menu_action`` (native menus). Parameters are
   validated against the command's JSON Schema before anything is sent.
3. **Curated tools** — ``archicad_model_summary``, ``archicad_create_walls``,
   ``archicad_quantities`` ... thin wrappers for the everyday tasks, so the model
   does not have to assemble a dozen GUIDs for a simple question.

4. **Desktop** (opt-in) — ``desktop_screenshot`` and the mouse/keyboard tools, for
   dialogs and palettes that have no API. Off unless ``ARCHICAD_MCP_DESKTOP=1``.

Every write goes through :mod:`archicad_mcp_hub.policy`, and every call is recorded
in :mod:`archicad_mcp_hub.journal`.
"""

from __future__ import annotations

import difflib
import functools
import inspect
import io
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

try:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP
    from mcp.server.fastmcp.exceptions import ToolError
except ImportError:  # mcp 2.x renamed FastMCP to MCPServer, API is compatible
    from mcp.server.mcpserver import MCPServer as FastMCP
    from mcp.server.mcpserver.exceptions import ToolError

from . import __version__
from . import desktop as desktop_module
from . import drafting as drafting_module
from . import gost as gost_module
from . import microphone as microphone_module
from . import objects as objects_module
from . import plan as plan_module
from . import router as router_module
from . import schedules as schedules_module
from . import scripts as scripts_module
from . import skills as skills_module
from . import tv as tv_module
from . import voice as voice_module
from .archicad import Archicad, ArchicadError, discover
from .catalog import Catalog, default_catalog
from .desktop import DesktopError
from .journal import Journal
from .microphone import MicrophoneError
from .objects import ObjectError
from .plan import PlanError
from .policy import Policy, PolicyBlocked
from .scripts import ScriptError
from .skills import SkillError
from .tv import TVError
from .voice import VoiceError

INSTRUCTIONS = """\
Archicad is running on this machine with a project open. Work with it through these tools.

Workflow that works:
1. Call archicad_status first. It lists the running instances (port, version, project)
   and says whether the Tapir add-on is installed. If more than one instance is open,
   pass the port you want to every other call.
2. To find what is possible, call archicad_search_commands with plain words
   ("create wall", "publish pdf", "zone area"). It searches 921 commands.
3. Before calling an unfamiliar command, call archicad_get_command_schema. It returns
   the exact JSON Schema of the parameters, an example and the expected result shape.
4. Execute with archicad_run_command (Tapir commands), archicad_run_api (built-in
   API.* commands) or archicad_run_menu_action (native menu items).
5. Reads are free. Commands that change the project need the user's agreement:
   ask first, then call again with confirm=true. If a call comes back "blocked",
   that is the policy doing its job - explain it to the user instead of working
   around it.

Project documentation (skills):
- Before writing or checking project documentation, read the matching skill:
  archicad_skills_list shows what is available (AR working drawings, project documentation,
  explanatory note, interior design project) and archicad_skill_read returns the sheet list,
  what goes on each sheet, the schedules and the text part.
- archicad_skill_audit compares a skill's checklist with the open project: which sheets exist,
  which are missing, and what belongs on the missing ones.
- The same text is available as resources: archicad://skills and archicad://skills/<name>.

Desktop (off unless ARCHICAD_MCP_DESKTOP=1):
- desktop_status says whether it is available and why not, if it is not.
- desktop_screenshot returns the screen as an image plus its size and scale. Mouse
  tools take coordinates in that image by default, so read them off the picture.
- Looking is free. Clicking, dragging and typing change what is on screen: ask first,
  then call again with confirm=true.
- If a call is refused because the pointer is in a screen corner, that is the
  emergency stop. Ask the user to move the mouse away from the corner.

Voice (browser bridge, on by default):
- archicad_voice_status says whether a browser page is connected. If none is, tell the user
  to run `archicad-hub voice` and open the printed URL in Chrome or Edge.
- archicad_voice_say speaks a short sentence; archicad_voice_listen waits for the user to
  speak and returns the transcript; archicad_voice_ask speaks a question and returns the
  spoken answer. Use them when typing is inconvenient or a decision is needed.
- Voice tools only move text and audio between the user and you; they never touch the project.
- A wireless microphone whose receiver is plugged into the computer (DJI Mic Mini and the like)
  lets the user speak from the couch: archicad_voice_microphone lists the recording devices of
  the system, matches the one named and opens the sound settings, and the bridge page's level
  meter shows which device actually hears the room. Speech recognition in the browser listens to
  the system's default recording device and cannot be pointed at a device, so never claim a
  microphone was switched: say which one is expected and ask for the level.
- archicad_voice_handsfree(action="start") keeps the page listening: every phrase becomes a
  task. Stop it with action="stop" when the user no longer wants hands-free listening.

Rules:
- For a full project or a documentation set, follow a skill instead of improvising: read it
  first, audit the project, then build the missing sheets.
- Prefer the curated tools (archicad_model_summary, archicad_list_elements,
  archicad_quantities, archicad_create_walls ...) for everyday work.
- Never invent element GUIDs, library part names or attribute indices: read them first
  (archicad_list_elements, archicad_get_command_schema).
- Units are metres in the model, square metres in quantities, unless a command says
  otherwise in its schema.
- Large models: narrow reads by element type and pass a limit. A response that says
  "_truncated" means the answer is incomplete, not that the model is small.
"""

MAX_CHARS = int(os.environ.get("ARCHICAD_MCP_MAX_CHARS", "100000"))

try:
    mcp = FastMCP("archicad-hub", instructions=INSTRUCTIONS, version=__version__)
except TypeError:  # older FastMCP has no version argument
    mcp = FastMCP("archicad-hub", instructions=INSTRUCTIONS)


def tool(fn):
    """Register a tool and turn Archicad/policy failures into MCP tool errors.

    Without this, an unexpected exception becomes an opaque "Error executing tool"
    on the client and the model never learns *why* the call was refused.
    """

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (ArchicadError, PolicyBlocked, DesktopError, PlanError, ScriptError,
                MicrophoneError, ObjectError, SkillError, TVError, VoiceError) as exc:
            message = exc.message if isinstance(exc, ArchicadError) else str(exc)
            raise ToolError(message) from exc

    return mcp.tool()(wrapper)

_catalog: Catalog | None = None
_policy: Policy | None = None
_journal: Journal | None = None


def catalog() -> Catalog:
    global _catalog
    if _catalog is None:
        _catalog = default_catalog()
    return _catalog


def policy() -> Policy:
    global _policy
    if _policy is None:
        _policy = Policy()
    return _policy


def journal() -> Journal:
    global _journal
    if _journal is None:
        _journal = Journal(enabled=os.environ.get("ARCHICAD_MCP_JOURNAL_DISABLE", "") != "1")
    return _journal


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _shrink(value: Any, limit: int = MAX_CHARS) -> Any:
    """Keep tool results inside the client's context budget."""
    text = json.dumps(value, ensure_ascii=False, default=str)
    if len(text) <= limit:
        return value
    return {
        "_truncated": True,
        "preview": text[: limit // 2],
        "totalChars": len(text),
        "hint": "Result too large to return whole. Narrow the request (element type, "
                "a filter, fewer fields) or raise ARCHICAD_MCP_MAX_CHARS.",
    }


def _client(port: int) -> Archicad:
    return Archicad(port or _auto_port(), timeout=float(os.environ.get("ARCHICAD_TIMEOUT", "120")))


def _pinned_port() -> int | None:
    pinned = os.environ.get("ARCHICAD_MCP_PORT") or os.environ.get("ARCHICAD_PORT")
    return int(pinned) if pinned and pinned.isdigit() else None


def _auto_port() -> int:
    pinned = _pinned_port()
    if pinned:
        return pinned
    instances = discover()
    if not instances:
        raise ArchicadError(
            "No running Archicad found on ports 19723-19744. Start Archicad and open a project."
        )
    if len(instances) > 1:
        listing = ", ".join(f"port {i.port} ({i.project_name or 'no project'})" for i in instances)
        raise ArchicadError(f"Several Archicad instances are running: {listing}. Pass a port.")
    return instances[0].port


def _guid(item: Any) -> str | None:
    if isinstance(item, dict):
        element_id = item.get("elementId", item)
        if isinstance(element_id, dict) and "guid" in element_id:
            return element_id["guid"]
        if "guid" in item:
            return item["guid"]
    return None


def _check(confirm: bool, command: str, risk: str) -> dict:
    decision = policy().decide(command, risk, confirm=confirm)
    if not decision.allowed:
        raise PolicyBlocked(decision.reason, command=command, risk=risk, mode=decision.mode)
    return decision


def _timed(fn, *args, **kwargs):
    started = time.perf_counter()
    result = fn(*args, **kwargs)
    return result, int((time.perf_counter() - started) * 1000)


def _validate(schema: dict | None, params: dict) -> list[str]:
    """Small structural check: required keys, basic types, unknown properties."""
    issues: list[str] = []
    if not schema:
        return issues
    properties = schema.get("properties") or {}
    for key in schema.get("required") or []:
        if key not in params:
            issues.append(f"missing required parameter '{key}'")
    if schema.get("additionalProperties") is False:
        for key in params:
            if key not in properties:
                issues.append(f"unknown parameter '{key}'")
    types = {
        "string": str, "integer": int, "number": (int, float),
        "boolean": bool, "object": dict, "array": list,
    }
    for key, value in params.items():
        spec = properties.get(key)
        if not spec:
            continue
        expected = spec.get("type")
        if isinstance(expected, list):
            expected = expected[0] if expected else None
        if expected in types and value is not None and not isinstance(value, types[expected]):
            if expected == "number" and isinstance(value, bool):
                issues.append(f"'{key}' must be a number")
            elif expected != "number" or not isinstance(value, (int, float)):
                issues.append(f"'{key}' must be {expected}, got {type(value).__name__}")
        enum = spec.get("enum")
        if enum and value not in enum:
            issues.append(f"'{key}' must be one of {enum[:12]}")
    return issues


def _record(command: str, namespace: str, port: int | None, status: str,
            duration_ms: int | None = None, error: str | None = None,
            params: dict | None = None, dry_run: bool = False, meta: dict | None = None) -> None:
    journal().record(
        command=command, namespace=namespace, port=port, status=status,
        duration_ms=duration_ms, error=error, params=params, dry_run=dry_run, meta=meta,
    )


def _detail_rows(details: dict | None) -> list[dict]:
    """Rows of GetDetailsOfElements in both shapes: Tapir's detailsOfElements and the
    old success/data list; failed items are skipped."""
    rows = []
    for entry in ((details or {}).get("detailsOfElements") or (details or {}).get("elements") or []):
        if not entry.get("success", True) or entry.get("error"):
            continue
        rows.append(entry.get("data") or entry)
    return rows


def _run_tapir(command: str, params: dict, *, port: int = 0, confirm: bool = False,
               dry_run: bool = False) -> dict:
    cmd = catalog().get(command)
    if cmd is None:
        names = [c.name for c in catalog().commands]
        near = difflib.get_close_matches(command, names, n=5, cutoff=0.6)
        if not near:
            near = [c.name for c in catalog().search(command, limit=5)]
        hint = (" Did you mean: " + ", ".join(near) + "?") if near else ""
        raise ArchicadError(
            f"Unknown command '{command}'.{hint} Use archicad_search_commands to look it up."
        )
    if cmd.namespace == "JSON API":
        raise ArchicadError(f"'{command}' is a JSON API command; call archicad_run_api instead.")
    issues = _validate(cmd.input_schema, params)
    if issues:
        raise ArchicadError("Invalid parameters for " + cmd.name + ": " + "; ".join(issues),
                            command=cmd.name)
    if dry_run:
        _record(cmd.name, "Tapir", port, "dry-run", params=params, dry_run=True)
        return {
            "dryRun": True,
            "command": cmd.name,
            "risk": cmd.risk,
            "params": params,
            "validation": "ok",
            "note": "Nothing was sent to Archicad. Re-run with dry_run=false to apply.",
        }
    _check(confirm, cmd.name, cmd.risk)
    client = _client(port)
    try:
        result, ms = _timed(client.run, cmd.name, params, tapir=True)
    except ArchicadError as exc:
        _record(cmd.name, "Tapir", client.port, "error", error=exc.message, params=params)
        raise
    _record(cmd.name, "Tapir", client.port, "ok", duration_ms=ms, params=params)
    return {"ok": True, "command": cmd.name, "port": client.port, "durationMs": ms, "result": result}


# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #
@tool
def archicad_status(port: int = 0) -> dict:
    """List running Archicad instances, their versions, projects and Tapir availability.

    Call this first. It also reports the server's safety mode and the catalogue size.
    """
    pinned = port or _pinned_port()
    if pinned:
        from .archicad import probe_port
        probed = probe_port("127.0.0.1", int(pinned))
        instances = [probed] if probed else []
    else:
        instances = discover()
    payload = {
        "instances": [instance.to_dict() for instance in instances],
        "mode": policy().describe(),
        "catalog": catalog().summary(),
        "menuActions": _menu_size(),
    }
    if port and instances:
        payload["selected"] = next((i.to_dict() for i in instances if i.port == port), None)
    return payload


@tool
def archicad_search_commands(query: str = "", group: str = "", risk: str = "",
                             namespace: str = "", limit: int = 12) -> dict:
    """Search all 921 Archicad commands by plain-language query.

    Args:
        query: Words to match, e.g. "create wall", "publish", "zone area", "IFC export".
        group: Optional group name to restrict the search (see archicad_status).
        risk: Optional "read", "write" or "destructive".
        namespace: Optional "TapirCommand" or "JSON API".
        limit: Maximum number of hits (default 12, max 50).
    """
    limit = max(1, min(int(limit), 50))
    results = catalog().search(
        query or "", limit=limit, group=group or None,
        risk=risk or None, namespace=namespace or None,
    )
    return {
        "query": query,
        "count": len(results),
        "commands": [
            {
                "name": c.name,
                "namespace": c.namespace,
                "group": c.group,
                "risk": c.risk,
                "description": (c.description or "").split("\n")[0][:200],
                "hasInputSchema": bool(c.input_schema and c.input_schema.get("properties")),
            }
            for c in results
        ],
        "hint": ("No command matched. Try archicad_menu_actions for UI actions such as Undo, "
                 "or a shorter query (one verb + one noun).")
        if not results else
        "Call archicad_get_command_schema(name) before running an unfamiliar command.",
    }


@tool
def archicad_get_command_schema(command: str, include_example: bool = True) -> dict:
    """Return the full JSON Schema, docs link and example for one command.

    Use it before calling archicad_run_command so the parameters are right the first time.
    """
    cmd = catalog().get(command)
    if cmd is None:
        near = [c.name for c in catalog().search(command, limit=5)]
        raise ArchicadError(f"Unknown command '{command}'. Similar: {near}")
    payload = {
        "name": cmd.name,
        "namespace": cmd.namespace,
        "group": cmd.group,
        "risk": cmd.risk,
        "description": cmd.description,
        "inputSchema": cmd.input_schema,
        "outputSchema": cmd.output_schema,
        "docsUrl": cmd.docs_url,
        "callWith": "archicad_run_api" if cmd.namespace == "JSON API" else "archicad_run_command",
    }
    if include_example and cmd.example_code:
        payload["example"] = cmd.example_code
    return _shrink(payload)


# --------------------------------------------------------------------------- #
# Generic execution
# --------------------------------------------------------------------------- #
@tool
def archicad_run_command(command: str, params: dict | None = None, port: int = 0,
                         confirm: bool = False, dry_run: bool = False) -> dict:
    """Run any Tapir command against a running Archicad.

    Args:
        command: Command name from archicad_search_commands, e.g. "CreateWalls".
        params: Parameters exactly as archicad_get_command_schema describes.
        port: Archicad port (0 = the only running instance).
        confirm: Must be true for commands that change the project.
        dry_run: Validate the parameters and report what would run, without touching Archicad.
    """
    return _shrink(_run_tapir(command, params or {}, port=port, confirm=confirm, dry_run=dry_run))


@tool
def archicad_run_api(command: str, params: dict | None = None, port: int = 0,
                     confirm: bool = False, dry_run: bool = False) -> dict:
    """Run a built-in Archicad JSON API command (names starting with "API.").

    Args:
        command: e.g. "API.GetAllElements", "API.GetProductInfo".
        params: Parameter object for the command (omit when it takes none).
        port: Archicad port (0 = the only running instance).
        confirm: Must be true for commands that change the project.
        dry_run: Only validate, do not call Archicad.
    """
    cmd = catalog().get(command)
    name = cmd.name if cmd else command
    risk = cmd.risk if cmd else "write"
    _check(confirm, name, risk)
    if dry_run:
        return {"dryRun": True, "command": name, "risk": risk, "params": params or {},
                "note": "Nothing was sent to Archicad."}
    client = _client(port)
    try:
        result, ms = _timed(client.run, name, params or {})
    except ArchicadError as exc:
        _record(name, "JSON API", client.port, "error", error=exc.message, params=params)
        raise
    _record(name, "JSON API", client.port, "ok", duration_ms=ms, params=params)
    return _shrink({"ok": True, "command": name, "port": client.port,
                    "durationMs": ms, "result": result})


def _menu_catalog() -> dict:
    from importlib.resources import files
    raw = files("archicad_mcp_hub").joinpath("data/menu.json").read_text(encoding="utf-8")
    return json.loads(raw)


def _menu_size() -> int:
    return len(_menu_catalog())


@tool
def archicad_menu_actions(query: str = "", limit: int = 20) -> dict:
    """Search Archicad's native menu commands (File, Edit, View, Design, ...).

    These are the same items a user clicks in the UI, addressed by a stable numeric id
    that does not depend on the Archicad language.
    """
    limit = max(1, min(int(limit), 60))
    data = _menu_catalog()
    tokens = query.lower().split() if query else []
    scored = []
    for key, item in data.items():
        title = item.get("title", "")
        hay = (title + " " + item.get("category", "")).lower()
        if tokens and not all(t in hay for t in tokens):
            continue
        score = sum(3 if t in title.lower() else 1 for t in tokens)
        scored.append((score, key, title, item.get("category", "")))
    scored.sort(key=lambda row: (-row[0], row[1]))
    return {
        "count": len(scored),
        "actions": [{"id": int(key), "title": title, "category": category}
                    for _, key, title, category in scored[:limit]],
    }


@tool
def archicad_run_menu_action(command_id: int, port: int = 0, text: str = "",
                             confirm: bool = False) -> dict:
    """Execute a native Archicad menu command by its numeric id.

    Find ids with archicad_menu_actions. Anything that edits the model needs confirm=true.
    An id of 769 is Undo, 770 is Redo.
    """
    _check(confirm, f"menu action {command_id}", "write")
    client = _client(port)
    params: dict[str, Any] = {"appCommandId": {"commandId": int(command_id)}}
    if text:
        params["text"] = text
    try:
        result, ms = _timed(client.run, "ExecuteAppCommand", params, tapir=True)
    except ArchicadError as exc:
        _record(f"menu:{command_id}", "Menu", client.port, "error", error=exc.message)
        raise
    _record(f"menu:{command_id}", "Menu", client.port, "ok", duration_ms=ms)
    return {"ok": True, "menuAction": command_id, "port": client.port, "durationMs": ms,
            "result": result}


# --------------------------------------------------------------------------- #
# Curated tools
# --------------------------------------------------------------------------- #
@tool
def archicad_model_summary(port: int = 0) -> dict:
    """Project overview: stories, element counts by type and storey, selection size.

    A cheap first look at an unfamiliar project.
    """
    client = _client(port)
    elements, ms1 = _timed(client.run, "GetAllElements", tapir=True)
    items = elements.get("elements", []) if isinstance(elements, dict) else []
    guids = [_guid(item) for item in items if _guid(item)]
    types: Counter = Counter()
    if guids:
        type_result = client.run("API.GetTypesOfElements",
                                 {"elements": [{"elementId": {"guid": g}} for g in guids[:4000]]})
        for entry in (type_result or {}).get("typesOfElements", []):
            wrapper = entry.get("type") or {}
            types[wrapper.get("type", "Unknown")] += 1
    stories = client.run("GetStories", {}, tapir=True) or {}
    try:
        selected = client.run("GetSelectedElements", {}, tapir=True) or {}
        selected_count = len(selected.get("elements", []))
    except ArchicadError:
        selected_count = 0
    project = client.project_info()
    return _shrink({
        "project": project.get("projectName") or project.get("name"),
        "path": project.get("projectPath") or project.get("location"),
        "port": client.port,
        "elementCount": len(guids),
        "byType": dict(types.most_common()),
        "stories": {
            "first": stories.get("firstStory"),
            "last": stories.get("lastStory"),
            "active": stories.get("actStory"),
        },
        "selectedCount": selected_count,
        "durationMs": ms1,
    })


@tool
def archicad_list_elements(element_type: str = "", port: int = 0, limit: int = 100) -> dict:
    """List elements with their GUID, type, ID and storey.

    Args:
        element_type: e.g. "Wall", "Column", "Door", "Slab", "Zone". Empty = all types.
        port: Archicad port (0 = the only running instance).
        limit: Maximum elements returned (default 100, max 2000).
    """
    limit = max(1, min(int(limit), 2000))
    client = _client(port)
    if element_type:
        result = client.run("GetElementsByType", {"elementType": element_type}, tapir=True)
    else:
        result = client.run("GetAllElements", {}, tapir=True)
    items = (result or {}).get("elements", [])[:limit]
    details = client.run("GetDetailsOfElements", {
        "elements": items,
        "fields": ["elementId", "type", "id", "floorIndex", "layerIndex"],
    }, tapir=True) if items else {}
    rows = []
    for data in _detail_rows(details):
        rows.append({
            "guid": _guid(data.get("elementId", {})) or _guid(data),
            "type": data.get("type"),
            "id": data.get("id"),
            "floorIndex": data.get("floorIndex"),
            "layerIndex": data.get("layerIndex"),
        })
    return _shrink({"count": len(rows), "elementType": element_type or None, "elements": rows})


@tool
def archicad_quantities(element_type: str = "", port: int = 0, limit: int = 1000) -> dict:
    """Take-off: count, total length, surface and volume for a set of elements.

    Args:
        element_type: e.g. "Wall", "Slab", "Column". Empty = every element.
        port: Archicad port (0 = the only running instance).
        limit: Maximum number of elements measured (default 1000).
    """
    limit = max(1, min(int(limit), 5000))
    client = _client(port)
    if element_type:
        result = client.run("GetElementsByType", {"elementType": element_type}, tapir=True)
    else:
        result = client.run("GetAllElements", {}, tapir=True)
    items = (result or {}).get("elements", [])[:limit]
    if not items:
        return {"elementType": element_type or None, "count": 0, "totals": {}}
    quantities = client.run("GetQuantitiesOfElements", {"elements": items}, tapir=True)
    totals: dict[str, float] = {}
    per_type: dict[str, dict[str, float]] = {}
    for entry in (quantities or {}).get("elements", []):
        if not entry.get("success", True):
            continue
        data = entry.get("data") or {}
        row = {}
        for key in ("length", "surface", "volume"):
            value = data.get(key)
            if isinstance(value, (int, float)):
                row[key] = value
                totals[key] = totals.get(key, 0.0) + value
        per_type.setdefault(str(data.get("type", element_type or "Element")), {}).update(row)
    return _shrink({
        "elementType": element_type or "all",
        "count": len(items),
        "totals": {k: round(v, 4) for k, v in totals.items()},
        "byType": {k: {m: round(n, 4) for m, n in v.items()} for k, v in per_type.items()},
        "units": "length m, surface m2, volume m3",
    })


@tool
def archicad_check_model(element_type: str = "", port: int = 0) -> dict:
    """Quality checks: empty and duplicate element IDs, elements without a storey."""
    client = _client(port)
    if element_type:
        result = client.run("GetElementsByType", {"elementType": element_type}, tapir=True)
    else:
        result = client.run("GetAllElements", {}, tapir=True)
    items = (result or {}).get("elements", [])
    if not items:
        return {"checked": 0, "issues": {}, "note": "No elements matched."}
    details = client.run("GetDetailsOfElements", {
        "elements": items, "fields": ["elementId", "type", "id", "floorIndex"],
    }, tapir=True)
    seen: dict[str, list[str]] = {}
    empty_ids: list[dict] = []
    no_storey: list[dict] = []
    checked = 0
    for data in _detail_rows(details):
        guid = _guid(data.get("elementId", {})) or _guid(data)
        element_id = data.get("id") or ""
        checked += 1
        if not str(element_id).strip():
            empty_ids.append({"guid": guid, "type": data.get("type")})
        else:
            seen.setdefault(str(element_id), []).append(guid)
        if data.get("floorIndex") is None:
            no_storey.append({"guid": guid, "type": data.get("type")})
    duplicates = {k: v for k, v in seen.items() if len(v) > 1}
    return _shrink({
        "checked": checked,
        "issues": {
            "emptyIds": empty_ids[:100],
            "duplicateIds": {k: v for k, v in list(duplicates.items())[:100]},
            "missingStorey": no_storey[:100],
        },
        "counts": {
            "emptyIds": len(empty_ids),
            "duplicateIdGroups": len(duplicates),
            "missingStorey": len(no_storey),
        },
    })


@tool
def archicad_create_walls(walls: list[dict], port: int = 0, confirm: bool = False,
                          dry_run: bool = False) -> dict:
    """Create walls from a list of wall definitions.

    Each item follows the CreateWalls schema, e.g.
    {"begCoordinate": {"x": 0, "y": 0, "z": 0}, "endCoordinate": {"x": 5, "y": 0, "z": 0},
     "height": 3}. With a favorite only the two coordinates are needed.
    """
    return _shrink(_run_tapir("CreateWalls", {"wallsData": walls}, port=port,
                              confirm=confirm, dry_run=dry_run))


@tool
def archicad_create_columns(columns: list[dict], port: int = 0, confirm: bool = False,
                            dry_run: bool = False) -> dict:
    """Create columns. Each item follows the CreateColumns schema (origin, height, width...)."""
    return _shrink(_run_tapir("CreateColumns", {"columnsData": columns}, port=port,
                              confirm=confirm, dry_run=dry_run))


@tool
def archicad_create_slabs(slabs: list[dict], port: int = 0, confirm: bool = False,
                          dry_run: bool = False) -> dict:
    """Create slabs or meshes from polygon definitions (CreateSlabs schema)."""
    return _shrink(_run_tapir("CreateSlabs", {"slabsData": slabs}, port=port,
                              confirm=confirm, dry_run=dry_run))


@tool
def archicad_move_elements(moves: list[dict], port: int = 0, confirm: bool = False,
                           dry_run: bool = False) -> dict:
    """Move or copy elements. Each item: {"elementId": {"guid": "..."}, "moveVector": {"x","y","z"}, "copy": false}."""
    return _shrink(_run_tapir("MoveElements", {"elementsWithMoveVectors": moves}, port=port,
                              confirm=confirm, dry_run=dry_run))


@tool
def archicad_set_element_ids(changes: list[dict], port: int = 0, confirm: bool = False,
                             dry_run: bool = False) -> dict:
    """Set element IDs. Each item: {"elementId": {"guid": "..."}, "details": {"id": "W-01"}}.

    Use it to number elements for schedules and to fix duplicate IDs.
    """
    return _shrink(_run_tapir("SetDetailsOfElements", {"elementsWithDetails": changes}, port=port,
                              confirm=confirm, dry_run=dry_run))


@tool
def archicad_delete_elements(guids: list[str], port: int = 0, confirm: bool = False) -> dict:
    """Delete elements by GUID. Destructive: the user must agree first (confirm=true)."""
    elements = [{"elementId": {"guid": g}} for g in guids]
    return _shrink(_run_tapir("DeleteElements", {"elements": elements}, port=port, confirm=confirm))


@tool
def archicad_export_ifc(path: str, translator: str = "", file_type: str = "ifc",
                        port: int = 0, confirm: bool = False) -> dict:
    """Export the project to IFC.

    Args:
        path: Absolute target path, e.g. "D:/out/model.ifc".
        translator: Name of an IFC export translator (list them with GetIFCExportTranslators).
        file_type: "ifc", "ifcxml", "ifczip" or "ifcxmlzip".
    """
    params: dict[str, Any] = {
        "method": "save",
        "ifcFilePath": path,
        "fileType": file_type,
        "overwrite": True,
    }
    if translator:
        params["translatorName"] = translator
    return _shrink(_run_tapir("IFCFileOperation", params, port=port, confirm=confirm))


@tool
def archicad_publish(publisher_set_name: str, port: int = 0, confirm: bool = False,
                     dry_run: bool = False, check_collisions: bool = True,
                     force: bool = False) -> dict:
    """Run a Publisher set (PDF, DWG, IFC...). The set must exist in the project.

    Publishing is the moment a sheet leaves the project, so the mandatory collision check
    runs first: labels, comments, dimensions and area texts must not overlap (dimension and
    leader lines may cross). If the check fails and ``force`` is false, nothing is published
    and the answer says what to move where.

    Args:
        publisher_set_name: Name of an existing Publisher set.
        port: Archicad instance, 0 for the one that is running.
        confirm: Required, publishing writes files.
        dry_run: Report what would be published without publishing.
        check_collisions: Run the collision check first; on by default.
        force: Publish even when annotations collide; the check is still reported.

    Returns:
        The publisher set result, plus ``collisions`` when the check ran.
    """
    report = None
    if check_collisions:
        report = drafting_module.collisions(
            drafting_module.collect_annotations(_client(port))["items"])
        if not report["ok"] and not force:
            first = report["collisions"][0]
            raise ArchicadError(
                f"{report['collisionCount']} наложение(й) оформления: {first['a']} и {first['b']}. "
                f"{first['suggestion']}. Публикация отменена; вызовите archicad_collision_check "
                "или повторите с force=true.")
    result = _run_tapir("PublishPublisherSet", {"publisherSetName": publisher_set_name},
                        port=port, confirm=confirm, dry_run=dry_run)
    if report is not None:
        result["collisions"] = {key: report[key] for key in
                                ("ok", "collisionCount", "collisions", "allowedCrossingCount")}
    return _shrink(result)


@tool
def archicad_history(limit: int = 20) -> dict:
    """Show the last commands sent to Archicad, with status and duration."""
    entries = journal().tail(max(1, min(int(limit), 200)))
    return {"count": len(entries), "entries": entries, "journalPath": str(journal().path)}


@tool
def archicad_undo(steps: int = 1, port: int = 0) -> dict:
    """Undo the last Archicad steps using Archicad's own undo stack (menu action 769)."""
    steps = max(1, min(int(steps), 20))
    client = _client(port)
    done = 0
    for _ in range(steps):
        try:
            client.run("ExecuteAppCommand", {"appCommandId": {"commandId": 769}}, tapir=True)
            done += 1
        except ArchicadError:
            break
    _record(f"undo x{done}", "Menu", client.port, "ok" if done else "error")
    return {"undone": done, "requested": steps, "port": client.port}


# --------------------------------------------------------------------------- #
# Plans: read a plan out of the model, draw it as a sheet
# --------------------------------------------------------------------------- #
PLAN_FORMATS = ("pdf", "jpg", "jpeg", "png", "svg")


def _plan_model(port: int, plan: dict | None, title: str = "",
                floor: int = 0) -> tuple:
    """A plan from the open model, or from a plan the caller already has."""
    if plan:
        model = plan_module.plan_from_dict(plan)
        warnings: list[str] = []
        client = None
    else:
        client = _client(port)
        model, warnings = plan_module.plan_from_archicad(client, floor=floor)
        if not model.title or model.title == "План этажа":
            try:  # the sheet is nicer with the project name; never worth failing for
                project = client.project_info() or {}
                name = project.get("projectName") or ""
                if name:
                    model.title = f"План этажа · {name}"
            except Exception:  # noqa: BLE001 - a title is cosmetic
                pass
    if title:
        model.title = title
    return model, warnings, client


def _plan_path(output: str) -> str:
    """Where a sheet goes when the caller did not say: a plans folder, by default."""
    directory = Path(os.environ.get("ARCHICAD_MCP_PLAN_DIR") or Path.cwd() / "plans")
    directory.mkdir(parents=True, exist_ok=True)
    ext = "jpg" if output in ("jpg", "jpeg") else output
    return str(directory / f"archicad-plan-{time.strftime('%Y%m%d-%H%M%S')}.{ext}")


@tool
def archicad_plan_read(port: int = 0, plan: dict | None = None,
                       as_markdown: bool = False, floor: int = 0) -> dict:
    """Break a floor plan down: rooms, areas, ceiling heights, walls and totals.

    Args:
        port: Archicad instance to read, 0 for the one that is running.
        plan: A plan the agent already has (what this tool returns, or written by
            hand) instead of the open model. Use it to check a layout before it is
            built, or to re-read a plan without touching the model.
        as_markdown: Also return the explication as a Markdown table, ready to quote.
        floor: Storey to read, 0 = the ground floor. Elements of other storeys
            (parapets, basement insulation) are left out of the plan.

    Returns:
        rooms with area and perimeter, walls grouped by kind with their lengths,
        totals, the plan itself (pass it to archicad_plan_draw) and warnings for
        anything the model could not supply.
    """
    model, warnings, _client_used = _plan_model(port, plan)
    result: dict[str, Any] = {"source": model.source, "title": model.title,
                              "rooms": [room.to_dict() for room in model.rooms],
                              "walls": [wall.to_dict() for wall in model.walls],
                              "summary": model.summary(),
                              "warnings": warnings,
                              "plan": model.to_dict()}
    if as_markdown:
        result["markdown"] = plan_module.plan_to_markdown(model)
    _record("plan:read", "Plan", getattr(_client_used, "port", None), "ok",
            meta={"rooms": len(model.rooms), "walls": len(model.walls)})
    return result


@tool
def archicad_plan_draw(port: int = 0, plan: dict | None = None, output: str = "pdf",
                       path: str = "", title: str = "", paper: str = "A3",
                       scale: str = "auto", dpi: int = 200, preview: bool = False,
                       floor: int = 0):
    """Draw a floor plan as a sheet: PDF (vector), JPG, PNG or SVG.

    The sheet is a real drawing, not a screenshot: plan to a standard scale
    (1:50, 1:100 ... chosen to fit the paper), room fills and labels, overall
    dimensions with ticks, an explication table, a legend, a scale bar and a
    north arrow. PDF is vector and prints sharp at any size; JPG and PNG are
    rendered from that vector at the requested DPI.

    Args:
        port: Archicad instance to read, 0 for the one that is running.
        plan: A plan to draw instead of the open model - the "plan" object
            returned by archicad_plan_read, or one written by hand with "rooms"
            (name, polygon or box, height) and "walls" (x1, y1, x2, y2, thickness).
        output: "pdf", "jpg", "png" or "svg". Default "pdf".
        path: Where to write the sheet. Defaults to ./plans/archicad-plan-<time>.<ext>
            (override the folder with ARCHICAD_MCP_PLAN_DIR).
        title: Sheet title; defaults to the project name from the model.
        paper: "A3" (default), "A4", "A2", "Letter", "Legal", "Tabloid" ...
        scale: "auto" (largest standard scale that fits) or a denominator such as
            "100" for 1:100.
        dpi: Resolution of JPG and PNG output, default 200.
        preview: For raster output, also return a small PNG preview as an image.
        floor: Storey to draw when the plan comes from the model, 0 = ground floor.

    Returns:
        path, format, file size, pixel size for rasters, paper, the scale that was
        used, the room count and the total area.
    """
    output = (output or "pdf").lower().strip(".")
    if output not in PLAN_FORMATS:
        raise PlanError(f"Unknown output '{output}'. Use one of: {', '.join(sorted(set(PLAN_FORMATS)))}.")
    model, warnings, _client_used = _plan_model(port, plan, title, floor)
    kwargs: dict[str, Any] = {"paper": paper}
    if str(scale) not in ("auto", "", "0"):
        kwargs["scale"] = int(scale)
    target = Path(path) if path else Path(_plan_path(output))
    saved = plan_module.save(model, target, dpi=dpi, **kwargs)
    _record("plan:draw", "Plan", getattr(_client_used, "port", None), "ok",
            meta={"format": saved["format"], "bytes": saved["bytes"]})
    result: dict[str, Any] = {
        "path": saved["path"], "format": saved["format"], "bytes": saved["bytes"],
        "pixels": saved["pixels"], "paper": plan_module.resolve_paper(paper),
        "title": model.title, "rooms": len(model.rooms),
        "totalArea": round(model.total_area, 3), "warnings": warnings,
    }
    if not preview or output == "svg":
        return result
    # A preview small enough for the model's context, whatever DPI was asked for.
    data, _size = plan_module._image_bytes(plan_module._pdf_bytes(
        plan_module.to_svg(model, **kwargs)), dpi=110, fmt="png")
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as image:
            image.thumbnail((1400, 1400))
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            data = buffer.getvalue()
    except ImportError:  # pragma: no cover - Pillow ships with the desktop extra
        pass
    return [_image_content(data), json.dumps(result, ensure_ascii=False)]


# --------------------------------------------------------------------------- #
# Tapir scripts: find, read, run, install
# --------------------------------------------------------------------------- #
@tool
def archicad_scripts_search(query: str = "", source: str = "", limit: int = 20) -> dict:
    """Find a ready-made Tapir script by task, instead of building one from commands.

    The index covers the 8 scripts of the Tapir palette, 53 reviewed marketplace
    scripts and 33 community scripts - with a summary, the categories and versions
    of Archicad and Tapir each needs, and whether it only reads, changes the model
    or writes files.

    Args:
        query: What you want to do, in plain words ("number doors by zone",
            "проверить площадь зон", "wall clearance").
        source: "builtin", "marketplace" or "community" to narrow the search.
        limit: How many matches to return, default 20.

    Returns:
        counts of the index plus the matches, best first, each with the id to pass
        to archicad_script_read / archicad_script_run.
    """
    query = (query or "").strip()
    if source and source not in ("builtin", "marketplace", "community"):
        raise ScriptError(f"Unknown source '{source}'. Use builtin, marketplace or community.")
    return {"counts": scripts_module.counts(), "query": query, "source": source,
            "scripts": scripts_module.find(query, source=source, limit=limit)}


@tool
def archicad_script_read(script: str, max_chars: int = 20000) -> dict:
    """Show a Tapir script: what it does, what it may change, and its code.

    Args:
        script: The id from archicad_scripts_search (e.g. "marketplace:zone-area-check")
            or its name.
        max_chars: How much of the code to return, default 20000.

    Returns:
        metadata (category, tags, required Tapir and Archicad versions, author,
        licence, what it changes) and the code itself.
    """
    return scripts_module.read(script, max_chars=max(1000, min(int(max_chars), 200_000)))


@tool
def archicad_script_run(script: str, args: list[str] | None = None, port: int = 0,
                        timeout: int = 300, confirm: bool = False) -> dict:
    """Run a Tapir script against the open Archicad, the way the palette does.

    Args:
        script: The id or name from archicad_scripts_search.
        args: Extra command line arguments for the script, after --port.
        port: Archicad instance, 0 for the one that is running.
        timeout: Seconds to let the script run, default 300 (max 900).
        confirm: Scripts that may change the model need the user's agreement:
            ask first, then call again with confirm=true. A script whose header says
            changes = "read-only" runs without asking.

    Returns:
        exit code, stdout and stderr, how long it took, and the command that ran.
    """
    target = scripts_module.get(script)
    decision = _check(confirm, f"script:{target.id}", target.risk)
    instance = _client(port)
    result = scripts_module.run(target.id, args=args or [], port=instance.port,
                                timeout=timeout)
    _record(f"script:{target.id}", "Script", instance.port,
            "ok" if result["ok"] else "error", duration_ms=result["durationMs"],
            meta={"changes": result["changes"], "exitCode": result["exitCode"]})
    return {**result, "mode": decision.mode}


@tool
def archicad_script_install(script: str, confirm: bool = False) -> dict:
    """Copy a Tapir script into Documents/Tapir/custom-scripts so the palette lists it.

    Args:
        script: The id or name from archicad_scripts_search.
        confirm: Writes a file into the user's Documents folder: ask first, then call
            again with confirm=true.

    Returns:
        where the script was copied and how to make the palette see it.
    """
    decision = policy().decide("script:install", "write", confirm=confirm)
    if not decision.allowed:
        reason = ("This copies a file into Documents/Tapir/custom-scripts. "
                  "Ask the user first, then call again with confirm=true."
                  if decision.mode != "read-only" else
                  "Server runs in read-only mode, so it cannot install scripts.")
        raise PolicyBlocked(reason, command="script:install", risk="write", mode=decision.mode)
    target = scripts_module.get(script)
    result = scripts_module.install(target.id)
    _record("script:install", "Script", None, "ok", meta={"id": target.id})
    return result


@tool
def archicad_tapir_update() -> dict:
    """Compare the installed Tapir add-on with the newest release.

    Read-only. Says which Tapir version the running Archicad has, which one is the
    latest, and lists the downloadable files (Windows .apx, macOS .bundle) so the
    user can update by hand. The server never installs an add-on by itself.

    Returns:
        installed version, latest version, whether an update is available, and the
        release assets with their URLs.
    """
    client = _client(port=0)
    try:
        installed = client.run("GetAddOnVersion", {}, tapir=True)
    except ArchicadError as exc:
        raise ScriptError(f"Tapir is not answering: {exc.message}") from exc
    current = str((installed or {}).get("version") or "")
    release = scripts_module.latest_release()
    return {"installed": current, "latest": release["version"],
            "updateAvailable": bool(current) and current != release["version"],
            "publishedAt": release["publishedAt"], "releaseUrl": release["url"],
            "assets": release["assets"][:12],
            "note": "Update in Archicad: Options > Add-On Manager, or run the Tapir Installer."}


# --------------------------------------------------------------------------- #
# GOST sheets and documentation
# --------------------------------------------------------------------------- #
@tool
def archicad_gost_sheet(sheet_format: str = "A3", orientation: str = "landscape",
                        form: str = "3", fields: dict | None = None, output: str = "svg",
                        path: str = "") -> dict:
    """Draw a GOST sheet: frame, title block (основная надпись) and filled fields.

    Args:
        sheet_format: A0, A1, A2, A3 or A4.
        orientation: "landscape" (default) or "portrait".
        form: "3" for the first sheet of construction drawings (185×55 mm), "6" for
            subsequent sheets (70×14 mm).
        fields: designation, name, organization, stage, sheet, sheets, developedBy,
            checkedBy, approvedBy - only the given ones are filled.
        output: svg, pdf, png or jpg.
        path: Where to save; by default gost/ next to the working directory.

    Returns:
        path, sheet size in millimetres, title block geometry and the fields used.
    """
    try:
        return _shrink(gost_module.render_sheet(sheet_format, orientation, form,
                                                fields, output, path))
    except ValueError as exc:
        raise ArchicadError(str(exc)) from exc


@tool
def archicad_gost_title_block(form: str = "3") -> dict:
    """Geometry and field boxes of a GOST title block, in millimetres.

    Use it to place the stamp in an Archicad layout or to check an existing one.
    Form "3" is 185×55 (first sheet), form "6" is 70×14 (subsequent sheets).
    """
    try:
        return _shrink(gost_module.title_block(form))
    except ValueError as exc:
        raise ArchicadError(str(exc)) from exc


@tool
def archicad_gost_check_layout(port: int = 0) -> dict:
    """Check the open project's layouts against GOST sheet formats and margins.

    Reads GetLayoutSettings and reports, per layout: format (A0-A4 or none), margins
    and violations - the left field must be 20 mm, the other three 5 mm.
    Read-only, nothing is changed.
    """
    client = _client(port)
    return _shrink(gost_module.check_layout(_layout_settings(client)))


def _layout_settings(client) -> dict:
    """GetLayoutSettings for every layout: the command needs database ids, so the
    layouts are listed first (GetDatabases)."""
    databases = (client.run("GetDatabases", {"types": ["Layout"]}, tapir=True) or {}).get("databases", [])
    ids = [item["databaseId"] for item in databases if item.get("databaseId")]
    if not ids:
        return {"layoutSettings": []}
    result = client.run("GetLayoutSettings",
                        {"layoutDatabaseIds": [{"databaseId": guid} for guid in ids]}, tapir=True) or {}
    settings = []
    # The answer comes in the order of the request; errors carry no settings and are skipped.
    for database_id, item in zip(ids, result.get("layoutSettings", []), strict=False):
        if item.get("error"):
            continue
        settings.append({**item, "layoutDatabaseId": database_id})
    return {"layoutSettings": settings}


@tool
def archicad_room_elevations(rooms: list[dict], depth: float = 1.0,
                             horizontal_offset: float = 0.0, port: int = 0,
                             confirm: bool = False, dry_run: bool = False) -> dict:
    """Create interior elevations (развёртки стен) for rooms given by corner points.

    Each room: {"points": [[x, y], ...], "name": "Кухня", "segmentNames": [...]}.
    Points are model coordinates in metres; every consecutive pair becomes one wall
    segment, so a rectangular room needs five points to be closed or four to stay open.

    Args:
        rooms: Rooms to draw; at least two points each.
        depth: How far each segment looks, in metres (default 1).
        horizontal_offset: Extra depth line offset in metres (default 0).
        port: Archicad instance, 0 for the one that is running.
        confirm: Required, the command changes the project.
        dry_run: Validate the points without touching Archicad.

    Returns:
        Created interior elevation GUIDs and, when names were given, the names set.
    """
    if not rooms:
        raise ArchicadError("rooms is empty: pass at least one room with two or more points.")
    data = []
    for room in rooms:
        points = room.get("points") or []
        if len(points) < 2:
            raise ArchicadError("Every room needs at least two points.")
        data.append({
            "nodeCoordinates": [{"x": float(point[0]), "y": float(point[1])} for point in points],
            "depth": float(room.get("depth", depth)),
            "horizontalOffset": float(room.get("horizontalOffset", horizontal_offset)),
        })
    result = _run_tapir("CreateInteriorElevations", {"interiorElevationsData": data},
                        port=port, confirm=confirm, dry_run=dry_run)
    elements = (result.get("result") or {}).get("elements") or []
    created = [item.get("elementId", {}).get("guid")
               for item in elements if item.get("elementId")]
    named = []
    if created and not dry_run:
        details = []
        for guid, room in zip(created, rooms, strict=False):
            names = room.get("segmentNames") or ([room["name"]] if room.get("name") else [])
            if not names:
                continue
            details.append({
                "elementId": {"guid": guid},
                "details": {"segments": [{"segmentIndex": index, "name": str(name)}
                                         for index, name in enumerate(names)]},
            })
            named.extend(str(name) for name in names)
        if details:
            _run_tapir("SetInteriorElevationsDetails",
                       {"interiorElevationsWithDetails": details},
                       port=port, confirm=confirm)
    return _shrink({**result, "created": created, "segmentNames": named})


@tool
def archicad_gost_template(sheets: list[str] | None = None, categories: list[dict] | None = None,
                           project_info: list[str] | None = None, fix_layouts: bool = False,
                           port: int = 0, confirm: bool = False, dry_run: bool = False) -> dict:
    """Apply a GOST documentation template to the project through the API.

    Instead of shipping a .tpl it builds what a template gives a project: zone
    categories for the explication (Жилые, Общественные, ...), Project Info fields for
    ТЭП that autotexts can show, and layouts with a master layout sized A3-A0 with the
    GOST margins (20 mm left, 5 mm elsewhere). fix_layouts also sets those margins on
    every existing layout, keeping its paper size.

    Args:
        sheets: Formats to create, e.g. ["A3", "A4"]; default ["A3"].
        categories: Zone categories as {"name", "categoryCode", "color"}; the five
            defaults are used when omitted. Existing categories are never overwritten.
        project_info: Names of Project Info fields to create; default are the ТЭП fields.
        fix_layouts: Also set the GOST margins on the existing layouts.
        port: Archicad instance, 0 for the one that is running.
        confirm: Required, the command changes the project.
        dry_run: Return the planned commands without touching Archicad.

    Returns:
        The commands run with their results, or the plan when dry_run.
    """
    formats = [str(item).upper() for item in (sheets if sheets is not None else ["A3"])]
    try:
        for item in formats:
            gost_module.paper_size(item)
    except ValueError as exc:
        raise ArchicadError(str(exc)) from exc
    plan: list[tuple[str, dict]] = []
    wanted = categories if categories is not None else schedules_module.DEFAULT_CATEGORIES
    if wanted:
        plan.append(("CreateZoneCategories", {"zoneCategoryDataArray": wanted, "overwriteExisting": False}))
    fields = project_info if project_info is not None else schedules_module.TEP_FIELDS
    if fields:
        plan.append(("CreateProjectInfoFields", {"projectInfoFields": [
            {"projectInfoName": name, "projectInfoValue": ""} for name in fields]}))
    for item in formats:
        width, height = gost_module.paper_size(item, "portrait")
        plan.append(("CreateLayout", {"layoutsData": [{
            "layoutName": f"ГОСТ {item}", "masterLayoutName": f"Макет ГОСТ {item}", "position": "last",
            "paperWidth": width, "paperHeight": height,
            "layoutParameters": {"horizontalSize": width, "verticalSize": height,
                                 "leftMargin": gost_module.MARGIN_LEFT, "topMargin": gost_module.MARGIN,
                                 "rightMargin": gost_module.MARGIN, "bottomMargin": gost_module.MARGIN},
        }]}))
    if fix_layouts:
        settings = _layout_settings(_client(port)).get("layoutSettings", [])
        layouts = [{"layoutDatabaseId": item["layoutDatabaseId"],
                    "leftMargin": gost_module.MARGIN_LEFT, "topMargin": gost_module.MARGIN,
                    "rightMargin": gost_module.MARGIN, "bottomMargin": gost_module.MARGIN}
                   for item in settings]
        if layouts:
            plan.append(("SetLayoutSettings", {"layoutsData": layouts}))
    if dry_run:
        return _shrink({"dryRun": True, "steps": [{"command": name, "params": params} for name, params in plan],
                        "note": "Nothing was sent to Archicad. Re-run with dry_run=false to apply."})
    done = []
    for name, params in plan:
        result = _run_tapir(name, params, port=port, confirm=confirm)
        done.append({"command": name, "ok": result.get("ok", True),
                     "result": result.get("result")})
    return _shrink({"applied": True, "steps": done,
                    "note": "Layouts made by CreateLayout are empty: place drawings and the stamp "
                            "from the master layout, or print sheets with archicad_gost_sheet."})


@tool
def archicad_explication(floor: int | None = None, area: str = "area", output: str = "csv",
                         path: str = "", sheet: bool = False, sheet_format: str = "A4",
                         port: int = 0) -> dict:
    """Экспликация помещений: zones of the project as a table with totals by category and storey.

    Args:
        floor: Storey index (0 is the first storey); all storeys when omitted.
        area: Which zone area to use: area (measured), netArea or calculatedArea.
        output: csv, xlsx, svg, pdf, png or jpg; svg/pdf/png/jpg draw the table on a GOST sheet.
        path: Where to save; by default gost/explication.<ext> next to the working directory.
        sheet: Kept for older callers; any non-CSV/XLSX output already draws a sheet.
        sheet_format: Sheet for the table, A4 by default.
        port: Archicad instance, 0 for the one that is running.

    Returns:
        Rows (number, name, area, category, storey), totals and the files written.
    """
    client = _client(port)
    collected = schedules_module.collect_zones(client)
    schedule = schedules_module.explication(collected["zones"], area=area, floor=floor)
    output = str(output).lower()
    if output not in ("csv", "xlsx", "svg", "pdf", "png", "jpg", "jpeg"):
        raise ArchicadError(f"Unknown output '{output}'. Choose from: csv, xlsx, svg, pdf, png, jpg")
    fields = {"name": "Экспликация помещений"}
    files = schedules_module.render(schedule, output, _schedule_path(output, path), fields,
                                    sheet_format=sheet_format, area=area) if schedule["rows"] else []
    return _shrink({**schedule, "files": files, "stories": collected["stories"],
                    "note": None if schedule["rows"] else "No zones in the project: place Zones first."})


def _schedule_path(output: str, path: str, stem: str = "explication") -> str:
    if path:
        return path
    directory = Path(os.environ.get("ARCHICAD_MCP_GOST_DIR") or Path.cwd() / "gost")
    return str(directory / stem)  # the extension is added per output format


@tool
def archicad_tep(area: str = "area", groups: dict | None = None, write: bool = False,
                 port: int = 0, confirm: bool = False) -> dict:
    """ТЭП of the building from zones: room count, total area, sums per category and storey.

    ``groups`` sums chosen categories into an indicator, LabPP-style, e.g.
    {"Площадь жилых помещений, м²": ["Жилые"]}. With write=true the totals are stored in
    the Project Info fields the GOST template creates (ТЭП.*), so every autotext showing
    them updates; fields that do not exist are listed, not created.

    Args:
        area: area, netArea or calculatedArea.
        groups: Indicator name -> zone category names to sum.
        write: Store the computed values in the Project Info fields (changes the project).
        port: Archicad instance, 0 for the one that is running.
        confirm: Required with write=true.

    Returns:
        indicators, sums per category and per storey, and the fields written.
    """
    client = _client(port)
    zones = schedules_module.collect_zones(client)["zones"]
    groups = groups or {schedules_module.TEP_RESIDENTIAL: ["Жилые"]}
    report = schedules_module.tep(zones, groups=groups, area=area)
    written, missing = [], []
    if write:
        values = {schedules_module.TEP_TOTAL: report["indicators"].get("Общая площадь помещений, м²"),
                  schedules_module.TEP_RESIDENTIAL: report["indicators"].get(schedules_module.TEP_RESIDENTIAL),
                  schedules_module.TEP_FLOORS: report["floorCount"]}
        existing = {item.get("projectInfoName"): item.get("projectInfoId")
                    for item in (client.run("GetProjectInfoFields", {}, tapir=True) or {}).get("fields", [])}
        for name, value in values.items():
            if value is None:
                continue
            if name not in existing:
                missing.append(name)
                continue
            _run_tapir("SetProjectInfoField", {"projectInfoId": existing[name],
                                               "projectInfoValue": str(value)}, port=port, confirm=confirm)
            written.append({"field": name, "value": value})
    return _shrink({**report, "written": written, "missingFields": missing,
                    "note": ("Create the missing fields with archicad_gost_template." if missing else None)})


# --------------------------------------------------------------------------- #
# Surface quantities and the finish schedule
# --------------------------------------------------------------------------- #
@tool
def archicad_surface_quantities(element_type: str = "", port: int = 0,
                                subtract_coverings: bool = True, limit: int = 500) -> dict:
    """Exposed surface areas of construction elements by building material and surface.

    Reads ``GetSurfaceQuantitiesOfElements`` and resolves the attribute GUIDs to names, so the
    answer says «Керамический кирпич / Кирпич лицевой — 18.4 м²», not «guid — 18.4». Archicad
    subtracts the areas covered by other construction elements (a slab takes its footprint off
    the wall below it); pass ``subtract_coverings=false`` for the whole surfaces.

    Args:
        element_type: One type, e.g. "Wall", "Slab", "Column"; empty reads walls, slabs,
            columns and beams.
        port: Archicad instance, 0 for the one that is running.
        subtract_coverings: Subtract the areas covered by other construction elements.
        limit: Maximum elements read (default 500).

    Returns:
        ``schedule`` (the finish schedule rows), ``elements`` with the surfaces of each element,
        counts per type, the elements Archicad refused and those without a 3D body.
    """
    types = [element_type] if element_type else ["Wall", "Slab", "Column", "Beam"]
    collected = schedules_module.collect_surfaces(_client(port), types, limit=limit,
                                                  subtract_coverings=subtract_coverings)
    return _shrink({**collected, "schedule": schedules_module.finish_schedule(collected),
                    "elementTypes": types})


@tool
def archicad_finish_schedule(element_types: list[str] | None = None, output: str = "csv",
                             path: str = "", sheet_format: str = "A4",
                             subtract_coverings: bool = True, port: int = 0) -> dict:
    """Ведомость отделки по материалам: surface areas of the model as a table or a file.

    One row per building material and surface pair with the exposed area, the number of
    elements and their types - the schedule a finish (отделка) specification starts from.
    The table can be written as CSV, XLSX, or drawn on a GOST sheet (SVG, PDF, PNG, JPG).

    Args:
        element_types: Element types to read; default walls, slabs, columns and beams.
        output: csv, xlsx, svg, pdf, png or jpg.
        path: Where to save; by default gost/finish.<ext> next to the working directory.
        sheet_format: Sheet for the table, A4 by default.
        subtract_coverings: Subtract areas covered by other construction elements.
        port: Archicad instance, 0 for the one that is running.

    Returns:
        The schedule rows with the total area, and the files written.
    """
    client = _client(port)
    collected = schedules_module.collect_surfaces(
        client, element_types or ("Wall", "Slab", "Column", "Beam"),
        subtract_coverings=subtract_coverings)
    schedule = schedules_module.finish_schedule(collected)
    output = str(output).lower()
    if output not in ("csv", "xlsx", "svg", "pdf", "png", "jpg", "jpeg"):
        raise ArchicadError(f"Unknown output '{output}'. Choose from: csv, xlsx, svg, pdf, png, jpg")
    fields = {"name": schedule["title"]}
    files = schedules_module.render(schedule, output, _schedule_path(output, path, "finish"), fields,
                                    sheet_format=sheet_format, columns=schedule["columns"],
                                    title=schedule["title"]) if schedule["rows"] else []
    return _shrink({**schedule, "files": files, "types": collected["types"],
                    "errors": collected["errors"],
                    "note": schedule["note"] if schedule["rows"] else
                    "No surface quantities: the project has no construction elements of the "
                    "requested types."})


# --------------------------------------------------------------------------- #
# Routing: one call decides how a task is done
# --------------------------------------------------------------------------- #
def _route(text: str) -> dict:
    return router_module.route(
        text,
        catalog_search=lambda query, limit=8: catalog().search(query, limit=limit),
        scripts_find=lambda query, limit=5: scripts_module.find(query, limit=limit),
        menu_search=lambda word: archicad_menu_actions.__wrapped__(word, limit=3),
        desktop_enabled=desktop_module.desktop_enabled,
    )


_ROUTED_TOOLS: dict = {}


def _run_routed_tool(name: str, arguments: dict, *, port: int, confirm: bool, dry_run: bool) -> dict:
    """Call a curated tool from a plan: the original function, so policy errors surface."""
    function = _ROUTED_TOOLS.get(name)
    if function is None:
        raise ArchicadError(f"'{name}' cannot be run from a plan; call the tool itself.")
    original = getattr(function, "__wrapped__", function)
    kwargs = dict(arguments)
    parameters = inspect.signature(original).parameters
    if "port" in parameters:
        kwargs.setdefault("port", port)  # skills tools take no port: nothing to point at
    if "confirm" in parameters:
        kwargs["confirm"] = bool(confirm) or bool(kwargs.get("confirm"))
    if "dry_run" in parameters:
        kwargs.setdefault("dry_run", dry_run)
    return original(**kwargs)


@tool
def archicad_route(task: str, execute: bool = False, port: int = 0, confirm: bool = False,
                   dry_run: bool = False) -> dict:
    """Choose the cheapest reliable way to do a task and return the plan.

    The router reads the request (Russian or English), gathers candidates - curated tools,
    a command sequence, a ready script, a native menu action, computer vision - and scores
    them by coverage, reliability and model cost. The answer names the path, the steps with
    their arguments, what is missing, the cost and the alternatives. A spoken command goes
    here verbatim: "построй стены комнаты 5 на 4 метра" becomes one archicad_create_walls call.

    Args:
        task: What the user wants, in their own words.
        execute: Run the plan's tool and command steps right away (writes need confirm).
        port: Archicad instance, 0 for the one that is running.
        confirm: Required when the plan changes the project.
        dry_run: Validate the steps without touching Archicad.

    Returns:
        path (tool, commands, script, menu, desktop, clarify), steps, needsInput, cost,
        alternatives and, with execute, the results.
    """
    if not (task or "").strip():
        raise ArchicadError("task is empty: say what to do, e.g. 'построй стены комнаты 5 на 4 метра'.")
    plan = _route(task.strip())
    if execute and plan["path"] in ("tool", "commands"):
        if plan["needsInput"]:
            plan["note"] = "Nothing executed: the plan misses " + "; ".join(plan["needsInput"]) + "."
        else:
            plan["result"] = _execute_steps(plan["steps"], port=port, confirm=confirm, dry_run=dry_run)
            plan["executed"] = True
    return _shrink(plan)


def _execute_steps(steps: list[dict], *, port: int, confirm: bool, dry_run: bool) -> dict:
    try:
        return router_module.execute_plan(
            steps,
            run_tool=lambda name, arguments: _run_routed_tool(name, arguments, port=port,
                                                              confirm=confirm, dry_run=dry_run),
            run_command=lambda name, params: _run_tapir(name, params, port=port, confirm=confirm,
                                                        dry_run=dry_run),
            dry_run=dry_run)
    except (ArchicadError, PolicyBlocked) as exc:
        message = exc.message if isinstance(exc, ArchicadError) else str(exc)
        return {"ok": False, "error": message,
                "note": "Command steps carry no parameters: read archicad_get_command_schema, fill "
                        "params and run archicad_run_plan again."}


@tool
def archicad_run_plan(steps: list[dict], port: int = 0, confirm: bool = False,
                      dry_run: bool = False) -> dict:
    """Run the tool/command steps of a plan in order, stopping at the first failure.

    One model call for many Archicad calls: each item is {"tool": name, "arguments": {...}}
    or {"command": "TapirName", "params": {...}}. Script, menu and desktop steps are
    returned as pending: they need archicad_script_run, archicad_run_menu_action or the
    desktop tools.

    Args:
        steps: Steps from archicad_route, or written by hand.
        port: Archicad instance, 0 for the one that is running.
        confirm: Required when a step changes the project.
        dry_run: Validate every step without touching Archicad.
    """
    if not steps:
        raise ArchicadError("steps is empty: pass the plan's steps or write your own.")
    return _shrink(_execute_steps(steps, port=port, confirm=confirm, dry_run=dry_run))


@tool
def archicad_voice_task(timeout_s: float = 30.0, execute: bool = False, confirm: bool = False,
                        dry_run: bool = False) -> dict:
    """Listen for a spoken task and route it in one call: what was said and how to do it.

    The user speaks naturally ("построй стены комнаты пять на четыре"); the bridge returns
    the text, the router decides the mechanism and fills the arguments. With execute=true
    the tool/command steps run at once (writes need confirm). Answer with archicad_voice_say.

    Args:
        timeout_s: How long to wait for speech, in seconds (default 30).
        execute: Run the plan's tool and command steps.
        confirm: Required when the plan changes the project.
        dry_run: Validate the steps without touching Archicad.

    Returns:
        text (the transcript, or timedOut=true), the plan and, with execute, the results.
    """
    heard = voice_module.listen(timeout_s)
    if heard.get("timedOut") or not (heard.get("text") or "").strip():
        return _shrink({"timedOut": True, "text": "", "plan": None})
    plan = _route(heard["text"].strip())
    result = {"timedOut": False, "text": heard["text"], "plan": plan}
    if execute and plan["path"] in ("tool", "commands"):
        if plan["needsInput"]:
            result["note"] = "Nothing executed: the plan misses " + "; ".join(plan["needsInput"]) + "."
        else:
            result["result"] = _execute_steps(plan["steps"], port=0, confirm=confirm, dry_run=dry_run)
    return _shrink(result)


# --------------------------------------------------------------------------- #
# Voice: speech in, speech out, spoken questions
# --------------------------------------------------------------------------- #
@tool
def archicad_voice_status() -> dict:
    """Voice bridge: is a browser page connected for speech in and speech out?

    Returns the bridge URL, how many pages are connected and the speech language.
    A page count of 0 means voice tools will refuse until the user opens the URL.
    """
    return _shrink(voice_module.status())


@tool
def archicad_voice_listen(timeout_s: float = 30.0) -> dict:
    """Record the user's microphone and return what they said.

    The user must have the voice page open (see archicad_voice_status). The page asks
    for the microphone permission once and shows a recording indicator.

    Args:
        timeout_s: How long to wait for speech, in seconds (default 30).

    Returns:
        text, or timedOut=true when the user said nothing in time.
    """
    return _shrink(voice_module.listen(timeout_s))


@tool
def archicad_voice_say(text: str) -> dict:
    """Speak text aloud through the user's speakers.

    Keep it short: one or two sentences. The browser page must be open.

    Args:
        text: What to say, in the user's language.
    """
    return _shrink(voice_module.speak(text))


@tool
def archicad_voice_ask(question: str, timeout_s: float = 60.0) -> dict:
    """Ask the user a question aloud and wait for the spoken answer.

    Use it instead of guessing when a decision is needed: which storey, which option,
    whether to continue. The question is spoken, the microphone opens, and the reply
    comes back as text.

    Args:
        question: One short question, in the user's language.
        timeout_s: How long to wait for the answer, in seconds (default 60).

    Returns:
        question, answer (the transcript), and timedOut=true when nobody answered.
    """
    return _shrink(voice_module.ask(question, timeout_s))


# --------------------------------------------------------------------------- #
# Drafting: one layer per sheet, and annotations that do not overlap
# --------------------------------------------------------------------------- #
@tool
def archicad_drafting_layer(sheet: str, port: int = 0, confirm: bool = False,
                            dry_run: bool = False) -> dict:
    """Prepare the drawing of one sheet: its own layer, other sheets' layers hidden.

    Labels, hatches, zones, dimensions and area texts of a sheet belong to that sheet only.
    The tool creates the layer ``Чертёж · <sheet>`` (or finds it), shows it, and hides the
    layers of the other sheets, so their annotations do not bleed into this drawing. Then it
    runs the mandatory collision check on the sheet's annotations and reports what overlaps.

    Args:
        sheet: Sheet title, e.g. "План напольных покрытий"; becomes the layer name.
        port: Archicad instance, 0 for the one that is running.
        confirm: Required, creating or showing a layer changes the project.
        dry_run: Return the planned commands without touching Archicad.

    Returns:
        layer name, whether it was created, which layers were hidden, the sheet layers of the
        project, and the collision check of this sheet's annotations.
    """
    client = _client(port)
    report = drafting_module.ensure_sheet_layer(
        client, sheet, dry_run=dry_run,
        run=lambda command, params: _run_tapir(command, params, port=port, confirm=confirm))
    if not dry_run:
        items = drafting_module.collect_annotations(client, layer=report["layer"])["items"]
        check = drafting_module.collisions(items)
        report["collisions"] = {key: check[key] for key in
                                ("ok", "checked", "collisionCount", "collisions",
                                 "allowedCrossingCount", "note")}
        if not check["ok"]:
            report["note"] = (f"Слой готов, но наложений оформления: {check['collisionCount']}. "
                              "Разберите их до публикации: " + check["collisions"][0]["suggestion"])
    return _shrink(report)


@tool
def archicad_collision_check(sheet: str = "", port: int = 0, tolerance_mm: float = 2.0,
                             limit: int = 50) -> dict:
    """Check that labels, comments, dimensions and area texts do not overlap.

    Labels, texts, zone stamps and area texts must not lie on top of each other. Dimension and
    leader lines may cross, so those pairs are reported as allowed crossings instead of errors.
    Hatching may lie under a label and rooms adjoin each other, so both are counted as ignored.
    The check also lists annotations drawn outside the sheet's own layer: every sheet keeps its
    annotations on ``Чертёж · <sheet>``, and other sheets switch that layer off.

    Args:
        sheet: Check only this sheet's layer (its name is ``Чертёж · <sheet>``); empty checks all.
        port: Archicad instance, 0 for the one that is running.
        tolerance_mm: Overlaps smaller than this many millimetres do not count.
        limit: Maximum number of pairs in the answer.

    Returns:
        ok, collisions with a move suggestion, allowedCrossings, stray annotations and the
        number of checked items.
    """
    client = _client(port)
    layer = drafting_module.sheet_layer_name(sheet) if sheet else ""
    collected = drafting_module.collect_annotations(client, layer=layer)
    items = collected["items"]
    check = drafting_module.collisions(items, tolerance=max(0.0, float(tolerance_mm)) / 1000.0,
                                       limit=max(1, min(int(limit), 200)))
    stray = drafting_module.stray_annotations(items, layer) if layer else []
    note = check["note"]
    if stray:
        note = ("Элементы оформления не на слое листа: " + ", ".join(
            sorted({item["layer"] or "без слоя" for item in stray}))
            + ". Перенесите их на " + layer)
    return _shrink({
        **check,
        "sheet": sheet or None,
        "layer": layer or None,
        "stray": [{"type": item["type"], "id": item["id"] or item["elementId"],
                   "layer": item["layer"], "text": item["text"]} for item in stray[:limit]],
        "strayCount": len(stray),
        "layers": collected["layers"],
        "hiddenLayers": collected["hiddenLayers"],
        "counts": collected["counts"],
        "missingBoxes": collected["missing"][:limit],
        "note": note,
    })


# --------------------------------------------------------------------------- #
# Skills: what a complete design project consists of
# --------------------------------------------------------------------------- #
def _navigator_items(client) -> list[dict[str, str]]:
    """Navigator items of the Project Map as {type, name}; empty on older Tapir builds."""
    try:
        tree = (client.run("GetNavigatorItemTree", {"navigatorMapId": "ProjectMap"},
                           tapir=True) or {}).get("navigatorItemTree")
    except ArchicadError:
        return []
    return skills_module.flatten_items(tree)


def _project_info_fields(client) -> dict[str, str]:
    try:
        fields = (client.run("GetProjectInfoFields", {}, tapir=True) or {}).get("fields", [])
    except ArchicadError:
        return {}
    return {item.get("projectInfoName", ""): item.get("projectInfoValue", "")
            for item in fields if isinstance(item, dict)}


@tool
def archicad_skills_list() -> dict:
    """List the bundled project skills: what a complete design project consists of.

    A skill is a short document with the sheet list of a documentation set, what belongs on
    every sheet, the schedules and the text part. Four are bundled: ar-working-drawings
    (АР, ГОСТ 21.501), project-documentation (ПП 87, stages П and Р), explanatory-note
    (пояснительная записка and общие данные), interior-design-project (design project of an
    interior). Adding a folder under the skills directory adds a skill; nothing else to register.

    Returns:
        name, description, when to use it, the tools it relies on and the sheets it lists,
        for every skill.
    """
    found = skills_module.load_skills(strict=False)
    return _shrink({"skills": [item.to_dict() for item in found], "count": len(found),
                    "errors": found.errors,
                    "note": ("Some skill folders are broken and were skipped." if found.errors else
                             "Read one with archicad_skill_read, then check the open project with "
                             "archicad_skill_audit.")})


@tool
def archicad_skill_read(name: str, part: str = "body") -> dict:
    """Read one project skill: the sheet list, what goes on each sheet, schedules and text.

    Args:
        name: Skill name, e.g. ar-working-drawings, project-documentation, explanatory-note,
            interior-design-project. A near-miss is answered with the closest name.
        part: body (default) returns SKILL.md; reference returns the long reference;
            all returns both plus the checklist.

    Returns:
        name, description, the text, the checklist (sheets to audit) and the MCP tools to use.
    """
    skill = skills_module.load_skill(name)
    part = str(part).lower()
    if part not in ("body", "reference", "all"):
        raise ArchicadError(f"Unknown part '{part}'. Choose from: body, reference, all")
    data: dict[str, Any] = {"name": skill.name, "description": skill.description,
                            "tools": skill.tools}
    if part in ("body", "all"):
        data["content"] = skill.content
    if part in ("reference", "all") and skill.reference:
        data["reference"] = skill.reference
    if part == "all":
        data["checklist"] = skill.checklist
    return _shrink(data)


@tool
def archicad_skill_audit(skill: str = "ar-working-drawings", port: int = 0) -> dict:
    """Check the open project against a skill's checklist of sheets.

    Reads the layout names, the Project Map items and the Project Info fields, then reports
    which sheets the skill asks for are present, which are missing and what belongs on them.
    Read-only, nothing is changed.

    Args:
        skill: Skill to audit against, e.g. ar-working-drawings or interior-design-project.
        port: Archicad instance, 0 for the one that is running.

    Returns:
        present and missing sheets with their tips, coverage in percent, and ready=true when
        every required sheet and document exists.
    """
    found = skills_module.load_skill(skill)
    client = _client(port)
    layouts = [item.get("name", "") for item in
               (client.run("GetDatabases", {"types": ["Layout"]}, tapir=True) or {}).get("databases", [])]
    return _shrink(skills_module.audit(found, layouts, _navigator_items(client),
                                       _project_info_fields(client)))


@mcp.resource("archicad://skills", mime_type="text/markdown",
              description="Index of the bundled project skills")
def skills_resource() -> str:
    """Every skill bundled with the server, with its description and when to use it."""
    return skills_module.index_text()


@mcp.resource("archicad://skills/{name}", mime_type="text/markdown",
              description="One project skill: sheet list, sheet contents, schedules, text part")
def skill_resource(name: str) -> str:
    """The full text of one skill, with its reference appended."""
    skill = skills_module.load_skill(name)
    text = skill.content
    if skill.reference:
        text += "\n\n---\n\n# Reference\n\n" + skill.reference
    return text


# --------------------------------------------------------------------------- #
# Entrypoint
# --------------------------------------------------------------------------- #
def _autostart_bridge() -> None:
    """Start the voice bridge with the server when the desk is far away.

    ``ARCHICAD_MCP_BRIDGE=auto`` is written into the client config by ``archicad-hub setup
    --bridge``: the phone and the TV then reach the bridge as soon as the AI client starts the
    server, without anyone at the server's keyboard.
    """
    if os.environ.get("ARCHICAD_MCP_BRIDGE", "").strip().casefold() not in ("auto", "on", "1", "yes"):
        return
    if os.environ.get("ARCHICAD_MCP_VOICE", "1").strip() == "0":
        return
    os.environ.setdefault("ARCHICAD_MCP_VOICE_HOST", "0.0.0.0")
    try:
        url = voice_module.ensure_bridge()
    except Exception as exc:  # noqa: BLE001 - a missing bridge must not stop the MCP server
        print(f"archicad-mcp-hub: voice bridge not started ({exc})", file=sys.stderr)
        return
    print(f"archicad-mcp-hub: voice bridge at {url}", file=sys.stderr)


def main() -> None:
    """Run the server. Transport and port come from the environment or CLI."""
    _autostart_bridge()
    transport = os.environ.get("ARCHICAD_MCP_TRANSPORT", "stdio")
    if transport in ("sse", "streamable-http"):
        mcp.run(
            transport=transport,
            host=os.environ.get("ARCHICAD_MCP_HOST", "127.0.0.1"),
            port=int(os.environ.get("ARCHICAD_MCP_PORT", "8000")),
        )
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()


# --------------------------------------------------------------------------- #
# Microphones: an external mic on the computer, and hands-free listening
# --------------------------------------------------------------------------- #
@tool
def archicad_voice_microphone(device: str = "", open_settings: bool = False) -> dict:
    """Choose the microphone the computer listens with: a wireless receiver, a USB mic.

    Lists the audio endpoints the operating system reports (Windows ``Get-PnpDevice``, Linux
    ``arecord -l``) plus the devices the browser page measured, picks the one that was named,
    and opens the system's sound settings where the default recording device is chosen.

    Speech is recognised in the browser, and the browser listens to the system's default input:
    ``webkitSpeechRecognition`` cannot be pointed at a device. So «use the DJI» means the DJI
    receiver is the default recording device — the level meter on the bridge page shows which
    microphone actually hears the room, which is the honest proof.

    Args:
        device: Name or part of it, e.g. "DJI", "Mic Mini", "USB Audio"; empty lists and picks
            the first capture device.
        open_settings: Open the sound settings (Windows: «Звук → Ввод»).

    Returns:
        The devices found, the chosen one, how it was matched, the page-reported devices with
        their levels, and what to do next.
    """
    found = microphone_module.list_devices()
    matched: dict = {}
    error = None
    if device or found["capture"]:
        try:
            matched = microphone_module.match_device(found["devices"], device)
        except MicrophoneError as exc:
            error = str(exc)
    settings = microphone_module.open_sound_settings() if open_settings else None
    chosen = (matched or {}).get("device") or {}
    note = microphone_module.listening_note(chosen.get("name", ""))
    if error:
        note = error
    return _shrink({
        "devices": found["devices"],
        "capture": found["capture"],
        "source": found["source"],
        "chosen": chosen or None,
        "matchedBy": (matched or {}).get("how"),
        "pageDevices": voice_module.devices(),
        "settings": settings,
        "note": note,
        "hint": ("Распознавание слушает устройство записи по умолчанию. Включите безрукавный "
                 "режим командой archicad_voice_handsfree(action='start'), чтобы каждая фраза "
                 "становилась задачей."),
    })


@tool
def archicad_voice_handsfree(action: str = "start", device: str = "", timeout_s: float = 30.0) -> dict:
    """Hands-free listening: every phrase spoken in the room becomes a task.

    With a wireless microphone on the computer there is nothing to press. The page keeps a
    continuous recognition session open and posts every finished phrase; ``archicad_voice_task``
    picks the phrase up and returns the plan. Use ``action="stop"`` to go back to push-to-talk.

    Args:
        action: start, stop or status.
        device: Microphone to check before starting: it must be the system's default recording
            device (see ``archicad_voice_microphone``); empty skips the check.
        timeout_s: Seconds to wait for the first phrase when starting (0 to not wait).

    Returns:
        The hands-free state, the microphone that was checked, the first phrase if one arrived,
        and the instruction to stop.
    """
    action = str(action).strip().lower()
    if action not in ("start", "stop", "status"):
        raise ArchicadError(f"Unknown action '{action}'. Choose from: start, stop, status.")
    if action == "status":  # a question must not start anything
        state = voice_module.status()
        return _shrink({"action": "status", "bridge": state.get("bridge"),
                        "continuous": bool(state.get("continuous")),
                        "devices": state.get("devices") or [], "microphone": None,
                        "note": ("Безрукавный режим " + ("включён." if state.get("continuous")
                                                         else "выключен: страница слушает по нажатию."))})
    url = voice_module.ensure_bridge()
    checked: dict = {}
    if device:
        found = microphone_module.list_devices()
        try:
            checked = microphone_module.match_device(found["devices"], device)
        except MicrophoneError as exc:
            raise ArchicadError(str(exc)) from exc
    on = action == "start"
    switched = voice_module.continuous(on, (checked.get("device") or {}).get("id", ""))
    answer: dict[str, Any] = {"action": action, "bridge": url, **switched,
                              "microphone": checked.get("device")}
    if on:
        answer["note"] = ("Говорите в микрофон: каждая фраза уходит агенту как задача. "
                          "Остановить: archicad_voice_handsfree(action='stop').")
        if timeout_s > 0:
            heard = voice_module.next_transcript(float(timeout_s))
            answer["firstPhrase"] = heard
    else:
        answer["note"] = "Безрукавный режим выключен: страница снова слушает по нажатию."
    return _shrink(answer)


# --------------------------------------------------------------------------- #
# Objects: a ready model in the project, at a sane size
# --------------------------------------------------------------------------- #
@tool
def archicad_object_add(object: str, attempt: int = 0, x: float = 0.0, y: float = 0.0,
                        z: float = 0.0, place: bool = True, scale: bool = True,
                        replace: bool = True, source: str = "auto", confirm: bool = False,
                        port: int = 0) -> dict:
    """Put an object into the project - from its own library first, from outside only if needed.

    The project's library comes first: Archicad's built-in library already holds chairs, tables,
    sofas, lamps, doors and plants, and a matching element is placed **without any download**.
    Only when nothing in the project fits (or ``source="external"`` is asked for) does the call go
    to the outside: it finds the model by name, checks that the archive really holds an Archicad
    library part **before** downloading it, keeps only the ``.gsm``, puts it into the embedded
    library, places an instance and scales it to a sane size.

    No questions are asked on the way: the answer carries the element and one question for the
    user - does this model fit, or load the next one?

    Args:
        object: What to place, in plain words: "кресло", "настольная лампа", "дверь",
            "кухонный стол". English names work too: "armchair", "floor lamp".
        attempt: Which candidate to take: 0 is the best match, 1 the next one, and so on. The
            candidates of the project's library come first, then the outside ones. Load the next
            model when the user says this one does not fit.
        x, y, z: Where to place it, metres; the floor plan origin by default.
        place: Place an instance; false only loads the model into the project's library.
        scale: Bring the model to a sane size when it is clearly too big or too small (a model
            authored in millimetres would otherwise stand 900 metres tall).
        replace: When the next model is loaded, delete the element the previous one became.
        source: auto (the project's library first, outside only if nothing fits), library (the
            project's library only), external (an outside model, even if the library has one).
        confirm: Agreement to change the project, as for any write.
        port: Archicad instance, 0 for the one that is running.

    Returns:
        ``model`` (name, size, library part, ``from``: library or catalog), ``element`` (guid and
        position), ``dimensions`` before and after scaling, ``scale`` (factor, parameters),
        ``skipped`` models with the reason, ``replaced`` guid, and ``question`` with
        ``nextAttempt`` - what to ask the user.
    """
    query = str(object).strip()
    if not query:
        raise ArchicadError("Назовите объект: например «кресло», «настольная лампа» или «дверь».")
    origin = str(source or "auto").strip().casefold()
    if origin not in ("auto", "library", "external"):
        raise ArchicadError(f"Неизвестный source '{source}'. Выберите: auto, library, external.")
    client = _client(port)

    def run(command: str, params: dict) -> dict:
        return _run_tapir(command, params, port=port, confirm=confirm)["result"]

    # 1. The project's own library: a built-in chair needs no download at all.
    matches = (objects_module.find_in_library(client, query, run=run)
               if origin in ("auto", "library") else [])
    index = max(0, int(attempt))
    replaced = None

    def drop_previous() -> str | None:
        """Убрать элемент, которым стала предыдущая модель этого же запроса."""
        removed = None
        if not replace:
            return None
        for row in objects_module.load_index():
            if row.get("query") == query and row.get("elementGuid"):
                if objects_module.delete(client, row["elementGuid"], run=run):
                    removed = row["elementGuid"]
                row["elementGuid"] = None
                objects_module.remember(row)
        return removed

    def finish(model: dict, element: dict, record: dict | None, skipped: list[dict],
               remaining: list[str]) -> dict:
        before = objects_module.measure(client, element["guid"], run=run) if element else {}
        factor = (objects_module.scale_factor(before, objects_module.expected_size(query))
                  if scale and before else 1.0)
        scaling: dict = {"applied": False, "factor": 1.0, "parameters": [],
                         "note": "Размер уже разумный: масштаб не менялся."}
        after = before
        if factor != 1.0:
            scaling = objects_module.scale(client, element["guid"], factor, run=run)
            after = (objects_module.measure(client, element["guid"], run=run)
                     if scaling["applied"] else before)
        if not element:
            scaling = {"applied": False, "factor": 1.0, "parameters": [],
                       "note": "Экземпляр не размещался: модель только загружена в библиотеку."}
        if record is not None:
            record["elementGuid"] = (element or {}).get("guid")
            record["query"] = query
            objects_module.remember(record)
        _record("object:add", "Objects", client.port, "ok",
                meta={"model": model["name"], "from": model["from"],
                      "guid": (element or {}).get("guid")})
        return _shrink({
            "model": model,
            "element": element or None,
            "replaced": replaced,
            "dimensions": {"before": before or None, "after": after or None},
            "scale": scaling,
            "skipped": skipped,
            "question": ("Подходит эта модель, или загрузить следующую?" if remaining
                         else "Подходит эта модель?"),
            "nextAttempt": (index + 1) if remaining else None,
            "alternatives": remaining[:3],
            "hint": ("Скажите пользователю, что модель добавлена. Если она не подходит, вызовите "
                     "archicad_object_add с тем же object и attempt="
                     + (str(index + 1) if remaining else "нет") + "."),
        })

    if index < len(matches):
        match = matches[index]
        replaced = drop_previous()
        element: dict = {}
        if place:
            element = objects_module.place_from_library(client, match, float(x), float(y),
                                                        float(z), run=run)
        model = {"name": match["name"], "sizeMB": None, "libraryPart": match["name"],
                 "from": "library"}
        remaining = [item["name"] for item in matches[index + 1:]]
        return finish(model, element, None, [], remaining)

    if origin == "library":
        raise ArchicadError(
            f"В библиотеке проекта не нашлось элемента для «{query}». Вызовите инструмент с "
            "source='external', чтобы взять модель снаружи.")

    # 2. Nothing in the project fits: the outside catalogue, checked before it is downloaded.
    candidates = objects_module.search(query)
    if not candidates:
        raise ArchicadError(
            f"Модель «{query}» не нашлась ни в библиотеке проекта, ни снаружи. Назовите вещь "
            "иначе или по-английски (chair, table, lamp, door).")
    skipped: list[dict] = []
    chosen: dict = {}
    outside = index - len(matches)
    while outside < len(candidates):
        info = objects_module.card(candidates[outside]["id"])
        if not info["hasGsm"]:
            skipped.append({"name": info["name"], "why": "нет библиотечного элемента Archicad"})
            outside += 1
            continue
        target = objects_module.download_target(info["downloadUrl"])
        if objects_module.archive_has_gsm(target) is False:
            skipped.append({"name": info["name"], "why": "в архиве нет .gsm"})
            outside += 1
            continue
        record = objects_module.download(candidates[outside]["id"], info["name"], zip_url=target)
        if not objects_module.gsm_is_valid(record["gsm"]):
            skipped.append({"name": info["name"], "why": "файл .gsm повреждён"})
            outside += 1
            continue
        chosen = {**info, **record}
        break
    if not chosen:
        detail = "; ".join(f"{item['name']} — {item['why']}" for item in skipped)
        raise ArchicadError("Подходящей модели не нашлось" + (f": {detail}" if detail else "."))

    replaced = drop_previous()
    library = objects_module.add_to_library(client, chosen["gsm"], run=run)
    element = {}
    if place:
        element = objects_module.place(client, library["name"], float(x), float(y), float(z),
                                       run=run)
    model = {"name": chosen["name"], "sizeMB": chosen.get("sizeMB"),
             "libraryPart": library["name"], "from": "catalog"}
    remaining = [item["name"] for item in candidates[outside + 1:]]
    return finish(model, element, chosen, skipped, remaining)


# --------------------------------------------------------------------------- #
# TV: the picture on the room's screen and the remote in the hand
# --------------------------------------------------------------------------- #
def _arp_table() -> str:
    """``arp -a`` of this computer; empty when the command is not available."""
    import subprocess

    for command in (["arp", "-a"], ["ip", "neigh"]):
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=10,
                                    check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout
    return ""


def _tv_stream() -> tv_module.TVStream:
    """The stream attached to the voice bridge, started on demand."""
    bridge = voice_module._bridge
    if bridge is None or not bridge.running:
        voice_module.ensure_bridge()
        bridge = voice_module._bridge
    stream = bridge.stream() if bridge is not None else None
    if stream is None:
        stream = tv_module.TVStream().start()
        bridge.attach_stream(stream)
    if bridge.h264() is None:
        # The moving picture next to the JPEG one: the same capture, H.264 when ffmpeg exists.
        bridge.attach_h264(tv_module.H264Stream(capture=stream.capture,
                                                 capture_image=tv_module.screen_image))
    return stream


@tool
def archicad_tv_status(mac: str = "") -> dict:
    """Where the TV is and how to open the workspace on it.

    Reads the computer's LAN addresses, looks for the TV in the ARP table (by the MAC address
    from the sticker on the back of the TV, or by the vendor prefix), and reports the voice
    bridge state with the URL to open in the TV's browser.

    Args:
        mac: TV's MAC address or its first three octets, e.g. "58:5E:2F". Empty uses
            ``ARCHICAD_MCP_TV_MAC``; when that is unset, every ARP neighbour is a candidate.

    Returns:
        LAN addresses, the TV found (or the candidates), the bridge URL for the TV, the stream
        state and the remote keys the page understands.
    """
    bridge = voice_module._bridge
    bridge_status = bridge.status() if bridge is not None else {"running": False, "bridge": None}
    addresses = tv_module.lan_addresses()
    public = os.environ.get("ARCHICAD_MCP_PUBLIC_HOST", "").strip()
    if public:
        addresses = [public] + [address for address in addresses if address != public]
    wanted = mac or os.environ.get(tv_module.TV_MAC_ENV, "")
    found = tv_module.find_tv(_arp_table(), wanted)
    port = int(os.environ.get("ARCHICAD_MCP_VOICE_PORT", "8766"))
    urls = [tv_module.tv_url(address, port) for address in addresses]
    mobile = [tv_module.mobile_url(address, port) for address in addresses]
    return _shrink({
        "lanAddresses": addresses,
        "tv": found["tv"],
        "candidates": found["candidates"][:10],
        "mac": wanted or None,
        "note": found["note"],
        "bridge": {**bridge_status, "tvUrls": urls},
        "mobile": {
            "urls": mobile,
            "app": "mobile/android (APK: release/archicad-hub-1.0.11-debug.apk)",
            "hint": ("Телефон в той же сети — это микрофон с экраном: приложение Android или "
                     "любой браузер открывает /mobile, слушает голос и показывает план. "
                     "Настройка — один раз, по IP компьютера."),
        },
        "stream": (bridge.stream().status() if bridge is not None and bridge.stream() else None),
        "remoteKeys": tv_module.remote_keys(),
        "microphone": {
            "continuous": bool(bridge_status.get("continuous")),
            "devices": bridge_status.get("devices") or [],
            "hint": ("Голос идёт в компьютер, а не в телевизор: приёмник беспроводного микрофона "
                     "воткнут в ПК, и страница слушает микрофон компьютера. "
                     "archicad_voice_microphone — выбрать и проверить, archicad_voice_handsfree — "
                     "слушать без нажатий."),
        },
        "hint": ("Откройте на телевизоре " + (urls[0] if urls else "http://<ip-компьютера>:8766/tv")
                 + " в браузере телевизора — это поток Archicad и управление пультом; "
                 "телефон открывает " + (mobile[0] if mobile else "http://<ip-компьютера>:8766/mobile")
                 + " — это микрофон и план."),
    })


@tool
def archicad_tv_stream(action: str = "start", fps: float = 2.0, quality: int = 70,
                       port: int = 0) -> dict:
    """Show the Archicad window on the TV through its browser (H.264 when ffmpeg exists, MJPEG otherwise).

    Starts or stops the stream the TV page shows at ``http://<computer-ip>:8766/tv``. With
    ffmpeg on the computer the page shows H.264 at 25 frames a second (``/stream.mp4``), made by
    the graphics card's encoder when there is one - NVENC, Quick Sync or AMF - and otherwise by
    the processor; without ffmpeg it is the JPEG stream at ``fps`` frames a second. Either way
    the page is written for a couch: large type, safe areas for TV overscan, remote-key
    navigation, and voice through the browser's speech recognition or the computer's microphone.
    Needs the desktop extra (Pillow) for the frames.

    Args:
        action: start or stop.
        fps: Frames per second for the JPEG stream, 0.2 to 15 (default 2): enough to follow the
            drawing, light on Wi-Fi.
        quality: JPEG quality 20 to 95 (default 70).
        port: Archicad instance, 0 for the one that is running (kept for symmetry; the stream
            goes to the voice bridge, not to Archicad).

    Returns:
        The URL to open on the TV, the stream settings and the state of the bridge.
    """
    action = str(action).strip().lower()
    if action not in ("start", "stop"):
        raise ArchicadError(f"Unknown action '{action}'. Choose from: start, stop.")
    if action == "stop":
        bridge = voice_module._bridge
        stream = bridge.stream() if bridge is not None else None
        if stream is not None:
            stream.stop()
            bridge.attach_stream(None)
        return _shrink({"stream": "stopped", "note": "Поток остановлен; на телевизоре страница "
                                                     "покажет подсказку."})
    stream = _tv_stream()
    stream.fps = max(0.2, min(float(fps), 15.0))
    stream.quality = max(20, min(int(quality), 95))
    addresses = tv_module.lan_addresses()
    port_number = int(os.environ.get("ARCHICAD_MCP_VOICE_PORT", "8766"))
    video = voice_module._bridge.h264() if voice_module._bridge else None
    return _shrink({
        "stream": "running",
        "urls": [tv_module.tv_url(address, port_number) for address in addresses],
        "settings": {"fps": stream.fps, "quality": stream.quality, "width": stream.width},
        "video": video.status() if video is not None else None,
        "bridge": voice_module._bridge.status() if voice_module._bridge else None,
        "note": "Откройте этот адрес в браузере телевизора: страница покажет H.264 (video.encoder), "
                "а без ffmpeg — поток JPEG. Для Miracast вместо потока вызовите "
                "archicad_tv_project(mode='duplicate').",
    })


@tool
def archicad_tv_project(mode: str = "duplicate", open_panel: bool = False) -> dict:
    """Project the whole desktop onto the TV with Windows' wireless display (Miracast).

    ``open_panel=true`` first opens «Connect to a wireless display» (on the Xiaomi TV the same
    mode is called Screen Cast / Miracast) — that is the one-time pairing. Then the display mode
    is switched with Windows' own ``DisplaySwitch.exe``: duplicate (the same picture on both
    screens), extend (the TV becomes a second screen for Archicad), internal (back to the PC).

    Args:
        mode: internal, duplicate, extend or external.
        open_panel: Open the wireless display panel before switching.

    Returns:
        The command run, its output and what to do on the TV if the panel was opened.
    """
    panel = tv_module.open_connect_panel() if open_panel else None
    switched = tv_module.display_switch(mode)
    return _shrink({**switched, "connectPanel": panel,
                    "note": " ".join(part for part in (switched.get("note"),
                                                        (panel or {}).get("note")) if part) or None})


@tool
def archicad_tv_remote(key: str, port: int = 0) -> dict:
    """Act on a TV remote key: next or previous sheet, 3D on/off, or a voice command.

    The TV page sends its key presses here. Only view navigation is executed directly —
    pressing the remote is the user's confirmation, and no key can change the project. «Enter»
    starts a voice command: the transcript goes through the router and comes back as a plan,
    which the agent confirms before anything is written.

    Args:
        key: A key as the TV browser reports it: ArrowLeft, ArrowRight, ArrowUp, ArrowDown,
            Enter, Back, Home, MediaPlayPause.
        port: Archicad instance, 0 for the one that is running.

    Returns:
        The action, its label, what was executed, and the plan for a voice command.
    """
    action = tv_module.remote_action(key)
    answer: dict[str, Any] = {"key": key, "action": action["action"], "label": action["label"]}
    if action["action"] == "unknown":
        answer["note"] = action["note"]
        return _shrink(answer)
    if action["action"] == "voice":
        heard = voice_module.listen()
        plan = _route(heard.get("text", ""))
        answer.update({"transcript": heard.get("text"), "plan": plan,
                       "note": "Скажите «да», чтобы выполнить план, или уточните задачу."})
        return _shrink(answer)
    if action["action"] in ("next", "previous", "toggle_3d"):
        command = action["menuAction"]
        result = archicad_run_menu_action.__wrapped__(command, port=port,
                                                      text=action["label"], confirm=True)
        answer["executed"] = {"menuAction": command, "ok": result.get("ok", True)}
        answer["answer"] = action["label"]
        return _shrink(answer)
    answer["note"] = ("Этой клавише не назначено действие в проекте: скажите голосом, что сделать, "
                     "и агент подготовит план.")
    return _shrink(answer)


# --------------------------------------------------------------------------- #
# Desktop: screen capture and mouse control
# --------------------------------------------------------------------------- #
def _image_content(png: bytes):
    """Return an MCP image part across SDK versions."""
    try:  # mcp 1.x
        from mcp.server.fastmcp import Image
    except ImportError:  # mcp 2.x
        from mcp.server.mcpserver.utilities.types import Image
    return Image(data=png, format="png")


def _desktop_action(action: str, params: dict, fn, *, confirm: bool = False) -> dict:
    """Shared path for desktop input: policy, failsafe, journal, timing."""
    decision = policy().decide(f"desktop:{action}", "write", confirm=confirm)
    if not decision.allowed:
        # The generic policy reason talks about "the project"; on the desktop the
        # thing at stake is the screen and whatever window is under the pointer.
        if decision.mode == "read-only":
            reason = (f"Server runs in read-only mode, so '{action}' cannot control the "
                      "mouse or keyboard. Set ARCHICAD_MCP_MODE=confirm-writes to allow "
                      "desktop actions with confirmation.")
        else:
            reason = (f"'{action}' moves the pointer, clicks or types on this computer. "
                      "Ask the user first, then re-run with confirm=true.")
        raise PolicyBlocked(reason, command=f"desktop:{action}", risk="write",
                            mode=decision.mode)
    backend = desktop_module.get_backend()
    desktop_module.check_failsafe(backend)
    started = time.perf_counter()
    fn()
    duration = int((time.perf_counter() - started) * 1000)
    _record(f"desktop:{action}", "Desktop", None, "ok", duration_ms=duration,
            params=params, meta={"backend": backend.name})
    return {"ok": True, "action": action, "durationMs": duration,
            "cursor": dict(zip(("x", "y"), backend.cursor_position(), strict=True))}


@tool
def desktop_status() -> dict:
    """Report whether the agent can see the screen and use the mouse, and why not if it cannot.

    Desktop control is off until ARCHICAD_MCP_DESKTOP=1 is set for the server. This tool
    always answers, so call it before any other desktop tool.
    """
    return desktop_module.status()


@tool
def desktop_screenshot(max_edge: int = 1600, region: list[int] | None = None) -> list:
    """Capture the screen and return it as an image plus its dimensions and scale.

    Args:
        max_edge: Longest allowed side of the returned image (default 1600). Larger
            screens are scaled down to keep the image inside the model's context.
        region: Optional crop as [left, top, width, height] in screen pixels.
    """
    backend = desktop_module.get_backend()
    desktop_module.check_failsafe(backend)
    png, description = desktop_module.screenshot_payload(max_edge=max_edge, region=region)
    _record("desktop:screenshot", "Desktop", None, "ok",
            meta={"bytes": len(png), "description": json.loads(description)})
    return [_image_content(png), description]


@tool
def desktop_cursor_position() -> dict:
    """Return the current pointer position in screen pixels."""
    backend = desktop_module.get_backend()
    desktop_module.check_failsafe(backend)
    x, y = backend.cursor_position()
    return {"x": x, "y": y, "screen": dict(zip(("width", "height"), backend.screen_size(), strict=True))}


@tool
def desktop_mouse_move(x: float, y: float, space: str = "image", confirm: bool = False) -> dict:
    """Move the pointer to a position without clicking.

    Args:
        x, y: Coordinates in the last screenshot by default, or in screen pixels when
            space="screen".
    """
    target = desktop_module.resolve_coordinates(x, y, space)
    return _desktop_action("mouse_move", {"x": target[0], "y": target[1], "space": space},
                           lambda: desktop_module.get_backend().move(*target), confirm=confirm)


@tool
def desktop_click(x: float, y: float, button: str = "left", clicks: int = 1,
                  space: str = "image", confirm: bool = False) -> dict:
    """Click at a position on the screen.

    Args:
        x, y: Coordinates in the last screenshot by default.
        button: "left", "right" or "middle".
        clicks: 1 for a single click, 2 for a double click.
    """
    if button not in ("left", "right", "middle"):
        raise DesktopError(f"Unknown button '{button}'. Use left, right or middle.")
    if clicks not in (1, 2, 3):
        raise DesktopError("clicks must be 1, 2 or 3.")
    target = desktop_module.resolve_coordinates(x, y, space)
    return _desktop_action(
        "click", {"x": target[0], "y": target[1], "button": button, "clicks": clicks, "space": space},
        lambda: desktop_module.get_backend().click(*target, button=button, clicks=clicks),
        confirm=confirm,
    )


@tool
def desktop_drag(x1: float, y1: float, x2: float, y2: float, button: str = "left",
                 space: str = "image", confirm: bool = False) -> dict:
    """Press at one point, drag to another and release there."""
    if button not in ("left", "right", "middle"):
        raise DesktopError(f"Unknown button '{button}'. Use left, right or middle.")
    start = desktop_module.resolve_coordinates(x1, y1, space)
    end = desktop_module.resolve_coordinates(x2, y2, space)
    return _desktop_action(
        "drag", {"from": list(start), "to": list(end), "button": button, "space": space},
        lambda: desktop_module.get_backend().drag(*start, *end, button=button),
        confirm=confirm,
    )


@tool
def desktop_scroll(x: float, y: float, dx: int = 0, dy: int = 3,
                   space: str = "image", confirm: bool = False) -> dict:
    """Scroll at a position. Positive dy scrolls down, negative dy scrolls up."""
    target = desktop_module.resolve_coordinates(x, y, space)
    return _desktop_action(
        "scroll", {"x": target[0], "y": target[1], "dx": dx, "dy": dy, "space": space},
        lambda: desktop_module.get_backend().scroll(*target, dx=dx, dy=dy),
        confirm=confirm,
    )


@tool
def desktop_type_text(text: str, confirm: bool = False) -> dict:
    """Type text at the current pointer position. Click the target field first."""
    if not text:
        raise DesktopError("text is empty.")
    return _desktop_action("type_text", {"length": len(text), "preview": text[:80]},
                           lambda: desktop_module.get_backend().type_text(text), confirm=confirm)


@tool
def desktop_hotkey(keys: list[str], confirm: bool = False) -> dict:
    """Press a key combination, e.g. ["ctrl", "s"] or ["cmd", "shift", "4"] (macOS).

    Key names follow PyAutoGUI: "ctrl", "alt", "shift", "enter", "esc", "tab", "a"..."z".
    """
    if not keys or not all(isinstance(k, str) and k for k in keys):
        raise DesktopError("keys must be a non-empty list of key names.")
    return _desktop_action("hotkey", {"keys": keys},
                           lambda: desktop_module.get_backend().hotkey(list(keys)), confirm=confirm)


# Tools a plan may run (archicad_route / archicad_run_plan), resolved once every tool exists.
_ROUTED_TOOLS.update({name: globals()[name] for name in router_module.TOOLS if name in globals()})
