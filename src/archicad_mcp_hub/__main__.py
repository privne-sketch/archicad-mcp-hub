"""Command line entry point: ``archicad-hub``.

    archicad-hub                     # start the MCP server on stdio
    archicad-hub serve --transport streamable-http --port 8765
    archicad-hub setup all           # write Codex/ChatGPT/Claude/Cursor/VS Code configs
    archicad-hub setup codex
    archicad-hub doctor              # what is installed, running, configured
    archicad-hub catalog --search wall --group "Element Commands"
    archicad-hub voice               # push-to-talk page: speech in, speech out
    archicad-hub tv --mac 58:5E:2F   # the workspace on the room's TV, remote as input
    archicad-hub mobile              # the phone as a microphone with a screen
    archicad-hub voice ask "Какой этаж?"
    archicad-hub uninstall cursor
"""

from __future__ import annotations

import argparse
import json
import sys
import time

from . import __version__


def _make_certificate(folder: str) -> tuple[str, str] | None:
    """A self-signed certificate for a bridge that sits behind its own address."""
    import subprocess
    from pathlib import Path

    target = Path(folder).expanduser()
    target.mkdir(parents=True, exist_ok=True)
    cert, key = target / "bridge.crt", target / "bridge.key"
    openssl = subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "825",
         "-subj", "/CN=archicad-hub", "-keyout", str(key), "-out", str(cert)],
        capture_output=True, text=True, check=False)
    if openssl.returncode != 0 or not cert.exists() or not key.exists():
        print("openssl не смог выпустить сертификат: поставьте openssl или передайте "
              "--tls-cert/--tls-key.")
        return None
    print(f"Сертификат: {cert} (самоподписанный, 825 дней). Телефон попросит доверять ему.")
    return str(cert), str(key)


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
    setup.add_argument("--bridge", action="store_true",
                       help="Also start the voice bridge with the server (a desk in another room)")
    setup.add_argument("--public-host", default="",
                       help="Static address or domain the phone and the TV reach the bridge at")

    sub.add_parser("doctor", help="Check Python, catalogue, Archicad, desktop, plan sheets, voice and client configs")

    voice = sub.add_parser("voice", help="Voice: speak, listen and ask through the browser")
    voice.add_argument("action", nargs="?", default=None, choices=["say", "ask", "status"])
    voice.add_argument("text", nargs="?", default="")
    voice.add_argument("--port", type=int, default=None, help="Bridge port (default 8766)")
    voice.add_argument("--lang", default=None, help="Speech language, e.g. ru-RU or en-US")
    voice.add_argument("--timeout", type=float, default=None, help="Seconds to wait for speech")
    voice.add_argument("--no-browser", action="store_true", help="Do not open the page yourself")
    voice.add_argument("--no-copy", action="store_true", help="Do not copy speech to the clipboard")
    voice.add_argument("--type", dest="type_text", action="store_true",
                       help="Paste each phrase into the focused window and press Enter")

    mobile = sub.add_parser("mobile", help="Phone: the room's microphone with a screen (/mobile)")
    mobile.add_argument("--port", type=int, default=None, help="Bridge port for the phone (default 8766)")
    mobile.add_argument("--mac", default="", help="TV MAC address, so the phone is shown the right TV")
    mobile.add_argument("--code", default="",
                        help="Code the phone must type once; kept in ~/.archicad-mcp-hub/bridge.code")
    mobile.add_argument("--tls-cert", default="", help="PEM certificate: the bridge speaks https")
    mobile.add_argument("--tls-key", default="", help="PEM private key for --tls-cert")
    mobile.add_argument("--make-cert", default="", metavar="DIR",
                        help="Write a self-signed certificate into DIR and serve https with it")

    tv = sub.add_parser("tv", help="TV: project the workspace onto the room's TV and use its remote")
    tv.add_argument("--port", type=int, default=None, help="Bridge port for the TV (default 8766)")
    tv.add_argument("--mac", default="", help="TV MAC address or its first three octets")
    tv.add_argument("--fps", type=float, default=2.0, help="Stream frames per second")
    tv.add_argument("--quality", type=int, default=70, help="JPEG quality 20-95")
    tv.add_argument("--no-stream", action="store_true", help="Only print the URL, do not stream")
    tv.add_argument("--project", default=None, choices=["internal", "duplicate", "extend", "external"],
                    help="Also switch the Windows display mode (Miracast)")

    catalog = sub.add_parser("catalog", help="Inspect the bundled command catalogue")
    catalog.add_argument("--search", default="")
    catalog.add_argument("--group", default="")
    catalog.add_argument("--risk", default="")
    catalog.add_argument("--limit", type=int, default=20)

    uninstall = sub.add_parser("uninstall", help="Remove the server entry from a client config")
    uninstall.add_argument("clients", nargs="*", default=[])

    return parser


def _arp_text() -> str:
    """``arp -a`` for the TV lookup; empty when the command is unavailable."""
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
        import os

        from . import setup as setup_module

        if args.bridge:
            os.environ["ARCHICAD_MCP_BRIDGE"] = "auto"
        if args.public_host:
            os.environ["ARCHICAD_MCP_PUBLIC_HOST"] = args.public_host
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

    if args.command == "voice":
        import os

        from . import voice as voice_module

        if args.port is not None:
            os.environ["ARCHICAD_MCP_VOICE_PORT"] = str(args.port)
        if args.lang:
            os.environ["ARCHICAD_MCP_VOICE_LANG"] = args.lang
        if args.action == "status":
            _print(voice_module.status())
            return 0
        if args.action in ("say", "ask") and not args.text:
            print(f"Usage: archicad-hub voice {args.action} \"text\"")
            return 2
        try:
            if args.action == "say":
                _print(voice_module.speak(args.text))
            elif args.action == "ask":
                _print(voice_module.ask(args.text, args.timeout or 60))
            else:
                return voice_module.run_console(copy=not args.no_copy,
                                                type_into_window=args.type_text,
                                                open_browser=not args.no_browser)
        except voice_module.VoiceError as exc:
            print(exc)
            return 1
        return 0

    if args.command == "mobile":
        import os

        from . import tv as tv_module
        from . import voice as voice_module

        if args.port is not None:
            os.environ["ARCHICAD_MCP_VOICE_PORT"] = str(args.port)
        if args.mac:
            os.environ[tv_module.TV_MAC_ENV] = args.mac
        if args.code:
            from . import voicebridge

            voicebridge.save_bridge_code(args.code)
            os.environ["ARCHICAD_MCP_BRIDGE_CODE"] = args.code.strip()
            print("Код доступа сохранён: ~/.archicad-mcp-hub/bridge.code (0600)")
        if args.make_cert:
            made = _make_certificate(args.make_cert)
            if made:
                os.environ["ARCHICAD_MCP_BRIDGE_CERT"], os.environ["ARCHICAD_MCP_BRIDGE_KEY"] = made
        if args.tls_cert or args.tls_key:
            if not (args.tls_cert and args.tls_key):
                print("Нужны оба: --tls-cert и --tls-key.")
                return 2
            os.environ["ARCHICAD_MCP_BRIDGE_CERT"] = args.tls_cert
            os.environ["ARCHICAD_MCP_BRIDGE_KEY"] = args.tls_key
        os.environ["ARCHICAD_MCP_VOICE_HOST"] = "0.0.0.0"  # the phone is not on localhost
        voice_module.ensure_bridge()
        port = voice_module.port()
        print(f"Мост: {voice_module._bridge.url}")
        public = os.environ.get("ARCHICAD_MCP_PUBLIC_HOST", "").strip()
        addresses = ([public] if public else []) + tv_module.lan_addresses()
        for address in addresses:
            print(f"Телефон (микрофон и план): {tv_module.mobile_url(address, port)}")
            print(f"Телевизор (поток Archicad): {tv_module.tv_url(address, port)}")
        print("Мост работает: Ctrl+C — остановить.")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            voice_module.stop_bridge()
        return 0

    if args.command == "tv":
        import os

        from . import tv as tv_module
        from . import voice as voice_module

        if args.port is not None:
            os.environ["ARCHICAD_MCP_VOICE_PORT"] = str(args.port)
        os.environ["ARCHICAD_MCP_VOICE_HOST"] = "0.0.0.0"  # the TV is not on localhost
        if args.mac:
            os.environ[tv_module.TV_MAC_ENV] = args.mac
        if args.project:
            _print(tv_module.display_switch(args.project))
        found = tv_module.find_tv(_arp_text(), args.mac or os.environ.get(tv_module.TV_MAC_ENV, ""))
        urls = [tv_module.tv_url(address, voice_module.port())
                for address in tv_module.lan_addresses()]
        if not args.no_stream:
            voice_module.ensure_bridge()
            stream = tv_module.TVStream(fps=args.fps, quality=args.quality).start()
            voice_module._bridge.attach_stream(stream)
            # The moving picture next to the JPEG one: H.264 when ffmpeg exists on this computer.
            video = tv_module.H264Stream(capture=stream.capture, capture_image=tv_module.screen_image)
            voice_module._bridge.attach_h264(video)
        print(f"TV: {found['tv']['ip'] if found['tv'] else 'не найден в arp-таблице'}")
        for url in urls:
            print(f"Откройте на телевизоре: {url}")
        for address in tv_module.lan_addresses():
            print(f"Телефон (микрофон и план): {tv_module.mobile_url(address, voice_module.port())}")
        if found["note"]:
            print(found["note"])
        if not args.no_stream:
            kind = video.encoder if video.encoder else f"JPEG, {stream.fps:g} кадра/с (нет ffmpeg)"
            print(f"Поток идёт ({kind}): Ctrl+C — остановить.")
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                stream.stop()
                voice_module.stop_bridge()
        return 0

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
