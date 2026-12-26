#!/usr/bin/env python3
"""Build ``data/tapir_scripts.json``: every Tapir script an agent can run.

The index is generated, not typed by hand, so it keeps up with Tapir:

* ``builtin-scripts/`` of ENZYME-APD/tapir-archicad-automation - read from the
  archive listing, then each script's ``# /// tapir`` header is parsed for its
  category, what it may change and the Tapir version it needs.
* ``marketplace/<slug>/listing.json`` - 53 reviewed scripts with summary, tags,
  author, licence and the Archicad versions they support.
* Three community repositories, listed from their archives.

Nothing but metadata is stored: the scripts themselves are downloaded on demand by
:mod:`archicad_mcp_hub.scripts`, from the ``url`` recorded here.

    python scripts/build_tapir_scripts_index.py            # rewrite the index
    python scripts/build_tapir_scripts_index.py --check    # exit 1 if out of date
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tarfile
import urllib.request
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "src" / "archicad_mcp_hub" / "data" / "tapir_scripts.json"

TAPIR = "https://raw.githubusercontent.com/ENZYME-APD/tapir-archicad-automation/main"
TAPIR_ARCHIVE = "https://github.com/ENZYME-APD/tapir-archicad-automation/archive/refs/heads/main.tar.gz"

# Community repositories worth knowing about, with what they are.
COMMUNITY = (
    ("ENZYME-APD/enzyme-tapir-scripts", "main", "Скрипты сообщества ENZYME: тепловые карты, конструктив, свойства"),
    ("fabioaugustoarq/tapir-archicad-scripts", "main", "Практика бразильского офиса: плинтусы, плиты по зонам, рельеф"),
    ("epfabian/archicad-tapir-tools", "main", "Штриховка насыпи между двумя рёбрами"),
)

USER_AGENT = "archicad-mcp-hub/scripts-index"


def fetch(url: str, timeout: int = 60) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        return response.read()


def archive_paths(url: str, prefix_stripped: bool = True) -> list[str]:
    """List a GitHub archive without keeping it: tar reads from memory."""
    with tarfile.open(fileobj=BytesIO(fetch(url)), mode="r:gz") as archive:
        names = [member.name for member in archive.getmembers()]
    if prefix_stripped:
        names = [name.split("/", 1)[1] if "/" in name else name for name in names]
    return names


def parse_tapir_header(source: str) -> dict:
    """Read the ``# /// tapir`` block: what the script may change and what it needs."""
    block = re.search(r"^#\s*///\s*tapir\s*\n(.*?)^#\s*///", source, re.S | re.M)
    result: dict = {}
    if not block:
        return result
    for line in block.group(1).splitlines():
        match = re.match(r"^#\s*([a-zA-Z-]+)\s*=\s*(.+?)\s*$", line)
        if not match:
            continue
        key, value = match.group(1), match.group(2)
        if key == "archicad-versions":
            result["archicadVersions"] = [int(v) for v in re.findall(r"\d+", value)]
        elif key == "min-tapir-version":
            result["minTapirVersion"] = value.strip('"')
        elif key == "changes":
            result["changes"] = value.strip('"')
        elif key == "category":
            result["category"] = value.strip('"')
    return result


def builtin_entries(paths: list[str]) -> list[dict]:
    files = sorted(p.rsplit("/", 1)[-1] for p in paths
                   if re.fullmatch(r"builtin-scripts/[^/]+\.py", p))
    entries = []
    for name in files:
        url = f"{TAPIR}/builtin-scripts/{name}"
        source = fetch(url).decode("utf-8", "replace")
        header = parse_tapir_header(source)
        docstring = re.search(r'"""(.*?)"""', source, re.S)
        summary = " ".join((docstring.group(1) if docstring else "").split())
        summary = summary.split(". ")[0][:220] if summary else name
        entries.append({
            "id": f"builtin:{name[:-3]}",
            "source": "builtin",
            "name": name[:-3],
            "file": name,
            "summary": summary,
            "category": header.get("category", "builtin"),
            "tags": ["built-in", "palette"],
            "changes": header.get("changes", "unknown"),
            "minTapirVersion": header.get("minTapirVersion", ""),
            "archicadVersions": header.get("archicadVersions", []),
            "license": "",
            "author": "ENZYME-APD",
            "url": url,
        })
    return entries


def marketplace_entries(paths: list[str]) -> list[dict]:
    # Only folders that really hold a script: marketplace/ itself has a README and
    # a JSON schema sitting next to the script folders.
    slugs = sorted({p.split("/")[1] for p in paths
                    if re.fullmatch(r"marketplace/[^/]+/listing\.json", p)})
    entries = []
    for slug in slugs:
        try:
            listing = json.loads(fetch(f"{TAPIR}/marketplace/{slug}/listing.json"))
        except Exception as exc:  # noqa: BLE001 - a broken listing must not stop the rest
            print(f"  ! marketplace/{slug}: {exc}", file=sys.stderr)
            continue
        latest = (listing.get("versions") or [{}])[-1]
        entry = listing.get("entry") or f"{listing.get('name', slug)}.py"
        entries.append({
            "id": f"marketplace:{slug}",
            "source": "marketplace",
            "name": listing.get("name") or slug,
            "file": entry,
            "summary": listing.get("summary", ""),
            "category": listing.get("category", ""),
            "tags": listing.get("tags", []),
            "changes": "unknown",
            "minTapirVersion": latest.get("minTapirVersion", ""),
            "archicadVersions": latest.get("archicadVersions", []),
            "license": listing.get("license", ""),
            "author": (listing.get("author") or {}).get("name", ""),
            "url": f"{TAPIR}/marketplace/{slug}/{entry}",
        })
    return entries


def community_entries() -> list[dict]:
    entries = []
    for repo, branch, note in COMMUNITY:
        try:
            paths = archive_paths(f"https://github.com/{repo}/archive/refs/heads/{branch}.tar.gz")
        except Exception as exc:  # noqa: BLE001
            print(f"  ! {repo}: {exc}", file=sys.stderr)
            continue
        files = [p for p in paths if p.endswith(".py") and "/." not in p]
        for path in files:
            name = path.rsplit("/", 1)[-1][:-3]
            entries.append({
                "id": f"community:{repo.split('/')[0]}/{name}",
                "source": "community",
                "name": name,
                "file": path.rsplit("/", 1)[-1],
                "summary": note,
                "category": "community",
                "tags": ["community"],
                "changes": "unknown",
                "minTapirVersion": "",
                "archicadVersions": [],
                "license": "unknown",
                "author": repo.split("/")[0],
                "url": f"https://raw.githubusercontent.com/{repo}/{branch}/{path}",
            })
    return entries


def build() -> dict:
    print("Tapir archive ...")
    paths = archive_paths(TAPIR_ARCHIVE)
    print(f"  {len(paths)} файлов")

    print("builtin-scripts ...")
    entries = builtin_entries(paths)
    print(f"  {len(entries)} скриптов")

    print("marketplace ...")
    entries += marketplace_entries(paths)
    print(f"  {len([e for e in entries if e['source'] == 'marketplace'])} скриптов")

    print("community ...")
    entries += community_entries()
    print(f"  {len([e for e in entries if e['source'] == 'community'])} скриптов")

    # The built-in and marketplace scripts import utilities/ and aclib/ from the
    # folder the palette runs them in; the index names those files so a run can put
    # them on PYTHONPATH.
    helpers = sorted(p for p in paths
                     if re.fullmatch(r"builtin-scripts/(utilities|aclib)/[^/]+\.py", p))

    entries.sort(key=lambda e: (e["source"], e["name"].lower()))
    ids = [e["id"] for e in entries]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise SystemExit(f"duplicate ids: {duplicates}")
    return {
        "schemaVersion": 1,
        "generatedBy": "scripts/build_tapir_scripts_index.py",
        "sources": {
            "builtin": TAPIR_ARCHIVE,
            "marketplace": TAPIR_ARCHIVE,
            "community": [repo for repo, _branch, _note in COMMUNITY],
        },
        "builtinHelpers": [f"{TAPIR}/{path}" for path in helpers],
        "counts": {
            "total": len(entries),
            "builtin": len([e for e in entries if e["source"] == "builtin"]),
            "marketplace": len([e for e in entries if e["source"] == "marketplace"]),
            "community": len([e for e in entries if e["source"] == "community"]),
        },
        "scripts": entries,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true",
                        help="compare with the file on disk instead of writing")
    args = parser.parse_args()

    index = build()
    payload = json.dumps(index, ensure_ascii=False, indent=2) + "\n"
    if args.check:
        current = TARGET.read_text(encoding="utf-8") if TARGET.exists() else ""
        if current != payload:
            print("index is out of date: run scripts/build_tapir_scripts_index.py")
            return 1
        print(f"index is up to date ({index['counts']['total']} scripts)")
        return 0

    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(payload, encoding="utf-8")
    print(f"\n{TARGET.relative_to(ROOT)}: {index['counts']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
