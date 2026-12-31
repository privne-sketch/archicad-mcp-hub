#!/usr/bin/env python3
"""Build the Archicad command catalogue bundled with archicad-mcp-hub.

Two sources are merged:

1. Tapir command reference (ENZYME-APD/tapir-archicad-automation, docs/commands/*.json).
   Each file carries a `schemaDefinitions` map; the build merges them, then rewrites
   every `#/Name` reference to `#/$defs/Name` and keeps only the transitive closure of
   definitions a command actually needs. That makes each command's input/output schema
   self-contained, which is what MCP clients expect.
2. Archicad JSON API (the built-in `API.*` commands). The list is parsed out of
   multiconn_archicad's generated official command modules: command name, docstring and
   parameter names. Schemas are permissive because the JSON API takes free-form
   parameter objects.

Usage:
    python scripts/build_catalog.py                 # use ./research snapshot, or download
    python scripts/build_catalog.py --download      # always fetch from GitHub
    python scripts/build_catalog.py --tapir-dir DIR # explicit snapshot
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
import urllib.request
from pathlib import Path

TAPIR_REPO = "ENZYME-APD/tapir-archicad-automation"
TAPIR_REF = "main"
MULTICONN_REPO = "SzamosiMate/multiconn_archicad"

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "src" / "archicad_mcp_hub" / "data" / "catalog.json"
DOCS_OUT = ROOT / "docs" / "COMMANDS.md"

# JSON API groups are derived from the multiconn module a command lives in.
MODULE_GROUPS = {
    "addon": "Add-On Commands",
    "attribute": "Attribute Commands",
    "basic": "Application Commands",
    "classification": "Classification Commands",
    "component": "Component Commands",
    "element_geometry": "Element Geometry Commands",
    "element_listing": "Element Commands",
    "element_relation": "Element Relation Commands",
    "layout_book": "Layout Book Commands",
    "navigator_tree": "Navigator Commands",
    "property": "Property Commands",
    "view_map": "View Map Commands",
}

# Commands that change the model or the project. Used for risk classification.
WRITE_HINTS = (
    "create", "set", "delete", "move", "rotate", "resize", "rename", "change",
    "add", "remove", "update", "apply", "assign", "publish", "save", "close",
    "open", "execute", "run", "import", "export", "send", "receive", "release",
    "reserve", "create_", "modify", "edit", "drag", "mirror", "split", "trim",
    "union", "subtract", "intersect", "clear", "reset", "renumber", "rebuild",
)
READ_HINTS = (
    "get", "is", "has", "list", "find", "check", "count", "calculate", "query",
    "validate", "describe", "search", "test", "dump", "collect",
)


# --------------------------------------------------------------------------- #
# Download helpers
# --------------------------------------------------------------------------- #
def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "archicad-mcp-hub"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def list_repo_files(repo: str, ref: str, path: str) -> list[str]:
    url = f"https://api.github.com/repos/{repo}/contents/{path}?ref={ref}"
    data = json.loads(fetch(url))
    return [item["name"] for item in data if item["type"] == "file"]


def download_tapir(ref: str) -> list[dict]:
    names = [n for n in list_repo_files(TAPIR_REPO, ref, "docs/commands") if n.endswith(".json")]
    files = []
    for name in names:
        url = f"https://raw.githubusercontent.com/{TAPIR_REPO}/{ref}/docs/commands/{name}"
        files.append(json.loads(fetch(url)))
    return files


def download_multiconn(ref: str) -> dict[str, str]:
    """Return {module_name: python_source} for the generated official API modules."""
    base = "src/multiconn_archicad/clients/unified_api/official"
    names = [n for n in list_repo_files(MULTICONN_REPO, ref, base) if n.endswith(".py")]
    out = {}
    for name in names:
        url = f"https://raw.githubusercontent.com/{MULTICONN_REPO}/{ref}/{base}/{name}"
        out[name[:-3]] = fetch(url).decode("utf-8")
    return out


# --------------------------------------------------------------------------- #
# Tapir catalogue
# --------------------------------------------------------------------------- #
def merge_definitions(files: list[dict]) -> dict:
    defs: dict = {}
    for doc in files:
        for name, schema in (doc.get("schemaDefinitions") or {}).items():
            defs.setdefault(name, schema)
    return defs


def collect_refs(node, found: set[str]) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/"):
            found.add(ref[2:])
        for value in node.values():
            collect_refs(value, found)
    elif isinstance(node, list):
        for value in node:
            collect_refs(value, found)


def inline_defs(schema, defs: dict) -> dict:
    """Return a self-contained schema: refs become #/$defs/Name, defs included."""
    if schema is None:
        return None
    needed: set[str] = set()
    collect_refs(schema, needed)
    # Transitive closure.
    queue = list(needed)
    while queue:
        name = queue.pop()
        if name not in defs:
            continue
        nested: set[str] = set()
        collect_refs(defs[name], nested)
        for item in nested - needed:
            needed.add(item)
            queue.append(item)

    def rewrite(node):
        if isinstance(node, dict):
            out = {}
            for key, value in node.items():
                if key == "$ref" and isinstance(value, str) and value.startswith("#/"):
                    out[key] = "#/$defs/" + value[2:]
                else:
                    out[key] = rewrite(value)
            return out
        if isinstance(node, list):
            return [rewrite(item) for item in node]
        return node

    result = rewrite(schema)
    if needed:
        result.setdefault("$defs", {})
        for name in needed:
            if name in defs:
                result["$defs"][name] = rewrite(defs[name])
    return result


def build_tapir(files: list[dict]) -> list[dict]:
    defs = merge_definitions(files)
    seen: dict[str, dict] = {}
    for doc in files:
        for cmd in doc.get("commands", []):
            name = cmd.get("name")
            if not name or name in seen:
                continue
            seen[name] = {
                "name": name,
                "namespace": "TapirCommand",
                "group": cmd.get("group") or "Uncategorised",
                "description": (cmd.get("description") or "").strip(),
                "version": cmd.get("version"),
                "archicadVersions": cmd.get("archicadVersions"),
                "inputSchema": inline_defs(cmd.get("inputSchema"), defs),
                "outputSchema": inline_defs(cmd.get("outputSchema"), defs),
                "docsUrl": cmd.get("docsUrl"),
                "exampleUrl": (cmd.get("example") or {}).get("url"),
                "exampleCode": (cmd.get("example") or {}).get("code"),
            }
    return list(seen.values())


# --------------------------------------------------------------------------- #
# JSON API catalogue
# --------------------------------------------------------------------------- #
def parse_official_module(source: str, module: str) -> list[dict]:
    tree = ast.parse(source)
    commands: list[dict] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Call):
                continue
            for arg in sub.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) \
                        and arg.value.startswith("API."):
                    commands.append({
                        "name": arg.value,
                        "namespace": "JSON API",
                        "group": MODULE_GROUPS.get(module, "JSON API Commands"),
                        "description": ast.get_docstring(node) or "",
                        "params": [a.arg for a in node.args.args if a.arg != "self"],
                    })
    return commands


def build_official(modules: dict[str, str]) -> list[dict]:
    out: dict[str, dict] = {}
    for module, source in modules.items():
        for cmd in parse_official_module(source, module):
            out.setdefault(cmd["name"], cmd)
    result = []
    for cmd in out.values():
        params = cmd["params"]
        props = {
            p: {"description": f"Parameter '{p}' of {cmd['name']} (see Archicad JSON API docs)."}
            for p in params
        }
        input_schema = {
            "type": "object",
            "properties": props,
            "additionalProperties": True,
        }
        result.append({
            "name": cmd["name"],
            "namespace": "JSON API",
            "group": cmd["group"],
            "description": cmd["description"],
            "inputSchema": input_schema,
            "outputSchema": None,
            "docsUrl": "https://archicadapi.graphisoft.com/",
        })
    return sorted(result, key=lambda c: c["name"])


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
READ_PREFIX = re.compile(
    r"^(Get|Is|Has|Find|List|Check|Count|Calculate|Query|Validate|Describe|Search|Test|Dump|Collect)(?=[A-Z])"
)


def classify(name: str) -> str:
    low = name.lower()
    if any(h in low for h in ("delete", "close", "remove", "clear", "reset")):
        return "destructive"
    # The leading verb decides: GetLayoutSettings reads, although "Settings" contains "set".
    if READ_PREFIX.match(name):
        return "read"
    if any(h in low for h in WRITE_HINTS):
        return "write"
    if any(h in low for h in READ_HINTS):
        return "read"
    return "unknown"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tapir-dir", type=Path, help="Local snapshot of docs/commands")
    ap.add_argument("--multiconn-dir", type=Path, help="Local multiconn official module dir")
    ap.add_argument("--download", action="store_true")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()

    if args.tapir_dir:
        files = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(args.tapir_dir.glob("*.json"))]
    elif args.download:
        print(f"Downloading Tapir command reference from {TAPIR_REPO}@{TAPIR_REF} ...")
        files = download_tapir(TAPIR_REF)
    else:
        snapshot = ROOT.parent / "research" / "ENZYME-APD_tapir-archicad-automation" / "docs" / "commands"
        if not snapshot.is_dir():
            print("No local snapshot; downloading.", file=sys.stderr)
            files = download_tapir(TAPIR_REF)
        else:
            files = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(snapshot.glob("*.json"))]

    tapir = build_tapir(files)
    print(f"Tapir commands: {len(tapir)}")

    if args.multiconn_dir:
        modules = {p.stem: p.read_text(encoding="utf-8") for p in sorted(args.multiconn_dir.glob("*.py"))}
    else:
        local = ROOT.parent / "research" / "SzamosiMate_multiconn_archicad" / \
            "src/multiconn_archicad/clients/unified_api/official"
        if local.is_dir():
            modules = {p.stem: p.read_text(encoding="utf-8") for p in sorted(local.glob("*.py")) if p.stem != "__init__"}
        else:
            print("Downloading JSON API command list ...", file=sys.stderr)
            modules = download_multiconn("main")

    official = build_official(modules)
    print(f"JSON API commands: {len(official)}")

    all_commands = []
    for cmd in tapir + official:
        cmd["risk"] = classify(cmd["name"])
        all_commands.append(cmd)

    groups: dict[str, int] = {}
    for cmd in all_commands:
        groups[cmd["group"]] = groups.get(cmd["group"], 0) + 1

    catalog = {
        "schemaVersion": 1,
        "generatedBy": "archicad-mcp-hub/scripts/build_catalog.py",
        "sources": {
            "tapir": {"repo": TAPIR_REPO, "ref": TAPIR_REF, "commands": len(tapir)},
            "jsonApi": {"repo": MULTICONN_REPO, "commands": len(official)},
        },
        "counts": {
            "total": len(all_commands),
            "tapir": len(tapir),
            "jsonApi": len(official),
            "groups": len(groups),
            "readOnly": sum(1 for c in all_commands if c["risk"] == "read"),
            "write": sum(1 for c in all_commands if c["risk"] == "write"),
            "destructive": sum(1 for c in all_commands if c["risk"] == "destructive"),
        },
        "groups": dict(sorted(groups.items())),
        "commands": sorted(all_commands, key=lambda c: (c["group"], c["name"])),
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(catalog, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Wrote {args.out} ({args.out.stat().st_size / 1024:.0f} KB), {len(all_commands)} commands")

    write_docs(catalog, DOCS_OUT)
    print(f"Wrote {DOCS_OUT}")
    return 0


def write_docs(catalog: dict, path: Path) -> None:
    lines = [
        "# Command catalogue",
        "",
        f"Generated by `scripts/build_catalog.py`. **{catalog['counts']['total']} commands** "
        f"({catalog['counts']['tapir']} Tapir + {catalog['counts']['jsonApi']} JSON API) "
        f"in {catalog['counts']['groups']} groups.",
        "",
        "| Group | Commands | Read | Write | Destructive |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for group, count in catalog["groups"].items():
        cmds = [c for c in catalog["commands"] if c["group"] == group]
        r = sum(1 for c in cmds if c["risk"] == "read")
        w = sum(1 for c in cmds if c["risk"] == "write")
        d = sum(1 for c in cmds if c["risk"] == "destructive")
        lines.append(f"| {group} | {count} | {r} | {w} | {d} |")
    lines += ["", "## Commands", ""]
    for cmd in catalog["commands"]:
        desc = (cmd["description"] or "").split("\n")[0][:160]
        lines.append(f"- **`{cmd['name']}`** ({cmd['namespace']}, {cmd['risk']}) — {desc}")
    lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
