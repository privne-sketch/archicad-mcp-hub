"""MCP server: one tool surface for everything Archicad can do.

Design
------
Three layers, so a model can go from "what is possible?" to "do it" without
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

Every write goes through :mod:`archicad_mcp_hub.policy`, and every call is recorded
in :mod:`archicad_mcp_hub.journal`.
"""

from __future__ import annotations

import difflib
import functools
import json
import os
import time
from collections import Counter
from typing import Any

try:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP
    from mcp.server.fastmcp.exceptions import ToolError
except ImportError:  # mcp 2.x renamed FastMCP to MCPServer, API is compatible
    from mcp.server.mcpserver import MCPServer as FastMCP
    from mcp.server.mcpserver.exceptions import ToolError

from . import __version__
from .archicad import Archicad, ArchicadError, discover
from .catalog import Catalog, default_catalog
from .journal import Journal
from .policy import Policy, PolicyBlocked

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

Rules:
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
        except (ArchicadError, PolicyBlocked) as exc:
            message = exc.message if isinstance(exc, ArchicadError) else exc.reason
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
    for entry in (details or {}).get("elements", []):
        if not entry.get("success", True):
            continue
        data = entry.get("data") or entry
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
    for entry in (details or {}).get("elements", []):
        if not entry.get("success", True):
            continue
        data = entry.get("data") or {}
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
                     dry_run: bool = False) -> dict:
    """Run a Publisher set (PDF, DWG, IFC...). The set must exist in the project."""
    return _shrink(_run_tapir("PublishPublisherSet", {"publisherSetName": publisher_set_name},
                              port=port, confirm=confirm, dry_run=dry_run))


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
# Entrypoint
# --------------------------------------------------------------------------- #
def main() -> None:
    """Run the server. Transport and port come from the environment or CLI."""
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
