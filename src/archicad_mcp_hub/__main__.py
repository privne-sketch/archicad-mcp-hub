"""Command line entry point: ``archicad-hub``.

    archicad-hub                     # start the MCP server on stdio
    archicad-hub serve --transport streamable-http --port 8765
    archicad-hub setup all           # write Codex/ChatGPT/Claude/Cursor/VS Code configs
    archicad-hub setup codex
    archicad-hub doctor              # what is installed, running, configured
    archicad-hub catalog --search wall --group "Element Commands"
    archicad-hub uninstall cursor
"""

from __future__ import annotations

import argparse
import json
import sys

from . import __version__


def _print(data) -> None:
    if isinstance(data, (dict, list)):
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
    else:
        print(data)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="archicad-hub",
        description="MCP server for Archicad: 921 commands, one tool surface.",
    )
    parser.add_argument("--version", action="version", version=f"archicad-mcp-hub {__version__}")
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="Start the MCP server (default)")
    serve.add_argument("--transport", default="stdio", choices=["stdio", "sse", "streamable-http"])
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)

    setup = sub.add_parser("setup", help="Register the server with an MCP client")
    setup.add_argument("clients", nargs="*", default=[], help="codex chatgpt claude cursor vscode windsurf gemini")
    setup.add_argument("--all", action="store_true", help="Configure every supported client")

    sub.add_parser("doctor", help="Check Python, catalogue, Archicad, desktop, plan sheets and client configs")

    catalog = sub.add_parser("catalog", help="Inspect the bundled command catalogue")
    catalog.add_argument("--search", default="")
    catalog.add_argument("--group", default="")
    catalog.add_argument("--risk", default="")
    catalog.add_argument("--limit", type=int, default=20)

    uninstall = sub.add_parser("uninstall", help="Remove the server entry from a client config")
    uninstall.add_argument("clients", nargs="*", default=[])

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command in (None, "serve"):
        import os

        from . import server
        if args.command == "serve":
            os.environ["ARCHICAD_MCP_TRANSPORT"] = args.transport
            os.environ["ARCHICAD_MCP_HOST"] = args.host
            os.environ["ARCHICAD_MCP_PORT"] = str(args.port)
        server.main()
        return 0

    if args.command == "setup":
        from . import setup as setup_module
        clients = setup_module.CLIENTS if args.all else (args.clients or ["codex"])
        for client in clients:
            if client not in setup_module.CLIENTS:
                print(f"Unknown client '{client}'. Choose from: {', '.join(setup_module.CLIENTS)}")
                return 2
        for client in clients:
            _print(setup_module.install(client))
        print("\nRestart the client, then verify with `archicad-hub doctor`.")
        return 0

    if args.command == "doctor":
        from . import doctor
        report = doctor.run()
        _print(report)
        return 0 if report["ok"] else 1

    if args.command == "catalog":
        from .catalog import default_catalog
        catalog = default_catalog()
        if not args.search and not args.group and not args.risk:
            _print({"summary": catalog.summary(), "groups": catalog.groups()})
        else:
            commands = catalog.search(args.search, limit=args.limit, group=args.group or None,
                                      risk=args.risk or None)
            _print({
                "count": len(commands),
                "commands": [
                    {"name": c.name, "namespace": c.namespace, "group": c.group,
                     "risk": c.risk, "description": (c.description or "").split("\n")[0][:160]}
                    for c in commands
                ],
            })
        return 0

    if args.command == "uninstall":
        from . import setup as setup_module
        clients = args.clients or list(setup_module.CLIENTS)
        for client in clients:
            _print(setup_module.uninstall(client))
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
