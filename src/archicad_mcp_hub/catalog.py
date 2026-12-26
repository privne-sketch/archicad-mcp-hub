"""Command catalogue: loading, searching and schema lookup.

The catalogue is a single JSON document produced by ``scripts/build_catalog.py``.
It merges the Tapir command reference (with full JSON Schemas) and the built-in
Archicad JSON API command list, so one search covers everything Archicad can do.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from importlib.resources import files
from pathlib import Path

_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9]+|[0-9]+")


def _singular(token: str) -> str:
    """Normalise plurals so "wall" matches "Walls" and "composite" matches "Composites".

    The "es" case needs care: "boxes" -> "box" and "matches" -> "match", but
    "composites" -> "composite" and "attributes" -> "attribute". Only words whose stem
    ends in a sibilant actually take "es" in the plural.
    """
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith("es"):
        stem = token[:-2]
        if stem.endswith(("s", "x", "z", "ch", "sh")):
            return stem
        return token[:-1]
    if len(token) > 3 and token.endswith("s"):
        return token[:-1]
    return token


def _tokens(text: str) -> list[str]:
    """Split camelCase, snake_case and kebab-case into lowercase tokens."""
    out: list[str] = []
    for chunk in _TOKEN.findall(text or ""):
        parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+", chunk)
        out.extend(parts)
        out.append(chunk.lower())
    seen: set[str] = set()
    unique: list[str] = []
    for token in out:
        token = token.lower()
        if token and token not in seen:
            seen.add(token)
            unique.append(token)
    return unique


@dataclass
class Command:
    name: str
    namespace: str
    group: str
    description: str
    risk: str
    input_schema: dict | None = None
    output_schema: dict | None = None
    docs_url: str | None = None
    example_code: str | None = None
    version: str | None = None
    archicad_versions: list | None = None
    _tokens: tuple[str, ...] = field(default=(), repr=False)

    @classmethod
    def from_dict(cls, data: dict) -> Command:
        return cls(
            name=data["name"],
            namespace=data.get("namespace", ""),
            group=data.get("group", ""),
            description=data.get("description", ""),
            risk=data.get("risk", "unknown"),
            input_schema=data.get("inputSchema"),
            output_schema=data.get("outputSchema"),
            docs_url=data.get("docsUrl"),
            example_code=data.get("exampleCode"),
            version=data.get("version"),
            archicad_versions=data.get("archicadVersions"),
            _tokens=tuple(_tokens(data["name"] + " " + data.get("group", "") + " " + data.get("description", ""))),
        )

    @property
    def writes(self) -> bool:
        return self.risk in ("write", "destructive")


class Catalog:
    """In-memory view over the bundled catalogue."""

    def __init__(self, data: dict):
        self.data = data
        self.commands: list[Command] = [Command.from_dict(c) for c in data["commands"]]
        self._by_name: dict[str, Command] = {c.name.lower(): c for c in self.commands}
        self._by_group: dict[str, list[Command]] = {}
        for cmd in self.commands:
            self._by_group.setdefault(cmd.group, []).append(cmd)

    @classmethod
    def load(cls, path: str | Path | None = None) -> Catalog:
        if path:
            return cls(json.loads(Path(path).read_text(encoding="utf-8")))
        raw = files("archicad_mcp_hub").joinpath("data/catalog.json").read_text(encoding="utf-8")
        return cls(json.loads(raw))

    # -- lookup ---------------------------------------------------------
    def get(self, name: str) -> Command | None:
        key = name.strip().lower()
        if key in self._by_name:
            return self._by_name[key]
        # Accept "TapirCommand.CreateWalls", "API.GetAllElements" style input.
        key = key.split(".")[-1]
        return self._by_name.get(key)

    def groups(self) -> dict[str, int]:
        return {group: len(cmds) for group, cmds in sorted(self._by_group.items())}

    def in_group(self, group: str) -> list[Command]:
        return list(self._by_group.get(group, []))

    # -- search ---------------------------------------------------------
    def search(self, query: str, *, limit: int = 12, group: str | None = None,
               risk: str | None = None, namespace: str | None = None) -> list[Command]:
        """Score commands against a free-text query.

        Name matches dominate, then group, then description. Query tokens are
        matched as prefixes so "wall" finds ``CreateWalls`` and "dimension"
        finds the dimension commands.
        """
        q_tokens = _tokens(query)
        scored: list[tuple[float, Command]] = []
        pool = self._by_group.get(group, []) if group else self.commands
        for cmd in pool:
            if risk and cmd.risk != risk:
                continue
            if namespace and cmd.namespace != namespace:
                continue
            name_tokens = {_singular(t) for t in _tokens(cmd.name)}
            score = 0.0
            for raw_token in q_tokens:
                token = _singular(raw_token)
                if not token:
                    continue
                if token in name_tokens:
                    score += 6.0
                elif any(t.startswith(token) for t in name_tokens):
                    score += 3.0
                elif token in cmd.group.lower():
                    score += 1.5
                elif token in cmd.description.lower():
                    score += 1.0
                elif token in cmd.namespace.lower():
                    score += 0.5
            compact_name = cmd.name.lower().replace("_", "").replace(" ", "")
            compact_query = "".join(q_tokens)
            if len(compact_query) > 3 and compact_query in compact_name:
                # The shorter the name relative to the query, the closer the match:
                # "create wall" should prefer CreateWalls over CreateWallThicknessDimensions.
                score += 4.0 * len(compact_query) / max(1, len(compact_name))
            if compact_query and compact_query == compact_name:
                score += 2.0
            if q_tokens and compact_name.startswith(_singular(q_tokens[0])):
                # Archicad names lead with the verb: PublishPublisherSet, DeleteElements...
                score += 3.0
            # Prefer commands that actually do something over exotic ones.
            if score >= 2.0:
                scored.append((score + (0.2 if cmd.writes else 0.0), cmd))
        scored.sort(key=lambda pair: (-pair[0], pair[1].name))
        return [cmd for _, cmd in scored[:limit]]

    def summary(self) -> dict:
        counts = self.data.get("counts", {})
        return {
            "total": counts.get("total", len(self.commands)),
            "tapir": counts.get("tapir"),
            "jsonApi": counts.get("jsonApi"),
            "groups": counts.get("groups"),
            "readOnly": counts.get("readOnly"),
            "write": counts.get("write"),
            "destructive": counts.get("destructive"),
        }


@lru_cache(maxsize=1)
def default_catalog() -> Catalog:
    return Catalog.load()
