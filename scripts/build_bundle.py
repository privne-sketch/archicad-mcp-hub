#!/usr/bin/env python3
"""Package the repository as an MCP bundle (`.mcpb`).

A bundle is a zip of the project with `manifest.json` at its root. Clients that support
bundles (Claude Desktop, and other MCP clients) install it with one click instead of
editing a config file.

    python scripts/build_bundle.py            # release/archicad-hub-1.0.0.mcpb
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "release"
EXCLUDE_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".ruff_cache",
                "dist", "release", "build", "research", "node_modules", ".idea", ".vscode",
                "gost"}  # gost/ is where the schedule tools write by default: generated output
EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".mcpb", ".log"}


def main() -> int:
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    version = manifest.get("version", "0.0.0")
    DIST.mkdir(exist_ok=True)
    target = DIST / f"archicad-hub-{version}.mcpb"

    files = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in EXCLUDE_DIRS for part in path.parts):
            continue
        if path.suffix in EXCLUDE_SUFFIXES:
            continue
        files.append(path)

    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(files):
            archive.write(path, path.relative_to(ROOT).as_posix())

    print(f"{target}  ({target.stat().st_size / 1024 / 1024:.1f} MB, {len(files)} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
