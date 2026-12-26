"""Change journal.

Every command that reaches Archicad is appended to ``~/.archicad-mcp-hub/journal.jsonl``
(override with ``ARCHICAD_MCP_JOURNAL``). The journal is what ``archicad_history``
reads and what makes a session auditable after the fact: which command, which
parameters, which instance, how long it took, and whether Archicad reported an error.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


def default_journal_path() -> Path:
    override = os.environ.get("ARCHICAD_MCP_JOURNAL")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".archicad-mcp-hub" / "journal.jsonl"


@dataclass
class Entry:
    ts: float
    command: str
    namespace: str
    port: int | None
    status: str
    duration_ms: int | None = None
    error: str | None = None
    params: dict | None = None
    dry_run: bool = False
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def _truncate(value: Any, limit: int = 1200) -> Any:
    text = json.dumps(value, ensure_ascii=False, default=str)
    if len(text) <= limit:
        return value
    return {"_truncated": True, "preview": text[:limit] + "…"}


class Journal:
    def __init__(self, path: Path | str | None = None, enabled: bool = True):
        self.path = Path(path) if path else default_journal_path()
        self.enabled = enabled

    def append(self, entry: Entry) -> None:
        if not self.enabled:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            record = entry.to_dict()
            record["params"] = _truncate(record.get("params"))
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        except OSError:
            # A broken journal must never break a working command.
            pass

    def record(self, *, command: str, namespace: str, port: int | None, status: str,
               duration_ms: int | None = None, error: str | None = None,
               params: dict | None = None, dry_run: bool = False,
               meta: dict | None = None) -> Entry:
        entry = Entry(
            ts=time.time(),
            command=command,
            namespace=namespace,
            port=port,
            status=status,
            duration_ms=duration_ms,
            error=error,
            params=params,
            dry_run=dry_run,
            meta=meta or {},
        )
        self.append(entry)
        return entry

    def tail(self, limit: int = 20) -> list[dict]:
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        out: list[dict] = []
        for line in lines[-limit:]:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return list(reversed(out))

    def clear(self) -> int:
        if not self.path.exists():
            return 0
        count = len(self.path.read_text(encoding="utf-8", errors="replace").splitlines())
        self.path.unlink(missing_ok=True)
        return count
