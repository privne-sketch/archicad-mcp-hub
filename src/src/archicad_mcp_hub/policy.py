"""Safety policy: which command may run, and when the model must confirm.

Modes (``ARCHICAD_MCP_MODE``):

``read-only``
    Only commands classified as reads reach Archicad. Nothing can change the model.
``confirm-writes`` (default)
    Reads run freely. Writes and destructive commands need ``confirm=True`` on the
    call, which the model only passes after the user agreed.
``full``
    Everything runs without an extra flag. For trusted, supervised sessions.

Risk comes from the catalogue and is derived from the command name. It is a guard
rail, not a proof: a command that merely *reads* can still be slow, and a command
classified as a write may be harmless.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

MODES = ("read-only", "confirm-writes", "full")
DEFAULT_MODE = "confirm-writes"


class PolicyBlocked(RuntimeError):
    """The policy refused to run this command."""

    def __init__(self, reason: str, *, command: str, risk: str, mode: str):
        super().__init__(reason)
        self.reason = reason
        self.command = command
        self.risk = risk
        self.mode = mode

    def to_dict(self) -> dict:
        return {
            "blocked": True,
            "reason": self.reason,
            "command": self.command,
            "risk": self.risk,
            "mode": self.mode,
        }


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    needs_confirm: bool = False
    risk: str = "unknown"
    mode: str = DEFAULT_MODE


class Policy:
    def __init__(self, mode: str | None = None, allow_destructive: bool | None = None):
        raw = (mode or os.environ.get("ARCHICAD_MCP_MODE") or DEFAULT_MODE).strip().lower()
        self.mode = raw if raw in MODES else DEFAULT_MODE
        if allow_destructive is None:
            allow_destructive = os.environ.get("ARCHICAD_MCP_ALLOW_DESTRUCTIVE", "").strip() in ("1", "true", "yes")
        self.allow_destructive = allow_destructive

    def decide(self, command: str, risk: str, *, confirm: bool = False) -> Decision:
        mode = self.mode
        if risk == "read":
            return Decision(True, "read", False, risk, mode)
        if mode == "read-only":
            return Decision(
                False,
                f"Server runs in read-only mode; '{command}' would change the project. "
                "Set ARCHICAD_MCP_MODE=confirm-writes to allow changes with confirmation.",
                False, risk, mode,
            )
        if risk == "destructive" and mode != "full" and not confirm:
            return Decision(
                False,
                f"'{command}' deletes or closes data. Re-run it with confirm=true "
                "after the user agreed to this exact action.",
                True, risk, mode,
            )
        if mode == "confirm-writes" and not confirm:
            return Decision(
                False,
                f"'{command}' changes the project. Ask the user first, then re-run with "
                "confirm=true.",
                True, risk, mode,
            )
        return Decision(True, "allowed", False, risk, mode)

    def describe(self) -> dict:
        return {"mode": self.mode, "allowDestructive": self.allow_destructive}
