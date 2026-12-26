"""HTTP client for a running Archicad.

Archicad exposes two command surfaces on the same local port:

* the built-in JSON API — ``{"command": "API.GetAllElements", "parameters": {...}}``
* the Tapir add-on, reached through ``API.ExecuteAddOnCommand`` with the
  ``TapirCommand`` namespace — this is where the other ~850 commands live.

Both return ``{"succeeded": bool, ...}``; failures carry an ``error`` object with a
``code`` and a ``message``. Nothing here writes to disk, and nothing is sent over the
network: every request goes to ``127.0.0.1``.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT_RANGE = range(19723, 19745)
TAPIR_NAMESPACE = "TapirCommand"


class ArchicadError(RuntimeError):
    """A command failed inside Archicad."""

    def __init__(self, message: str, *, code: Any = None, command: str | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.command = command

    def to_dict(self) -> dict:
        return {"error": self.message, "code": self.code, "command": self.command}


class NotRunning(RuntimeError):
    """No Archicad instance answered on the probed ports."""


@dataclass
class Instance:
    port: int
    host: str = DEFAULT_HOST
    version: int | None = None
    build: int | None = None
    language: str | None = None
    project_name: str | None = None
    project_path: str | None = None
    tapir: bool = False
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "port": self.port,
            "host": self.host,
            "version": self.version,
            "build": self.build,
            "language": self.language,
            "project": self.project_name,
            "path": self.project_path,
            "tapir": self.tapir,
            "notes": self.notes,
            "url": f"http://{self.host}:{self.port}",
        }


def _post(url: str, payload: dict, timeout: float) -> dict:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8", errors="replace"))


def _command_request(name: str, params: dict | None = None) -> dict:
    payload: dict[str, Any] = {"command": name}
    if params is not None:
        payload["parameters"] = params
    return payload


def tapir_request(name: str, params: dict | None = None) -> dict:
    """Wrap a Tapir command in the JSON API call that dispatches to the add-on."""
    return _command_request(
        "API.ExecuteAddOnCommand",
        {
            "addOnCommandId": {"commandNamespace": TAPIR_NAMESPACE, "commandName": name},
            "addOnCommandParameters": params or {},
        },
    )


class Archicad:
    """One connection to one running Archicad instance."""

    def __init__(self, port: int, host: str = DEFAULT_HOST, timeout: float = 120.0):
        self.port = port
        self.host = host
        self.timeout = timeout
        self.url = f"http://{host}:{port}/"

    # -- low level ------------------------------------------------------
    def post(self, payload: dict, timeout: float | None = None) -> dict:
        try:
            return _post(self.url, payload, timeout or self.timeout)
        except urllib.error.HTTPError as exc:  # Archicad answers 4xx/5xx with JSON
            try:
                return json.loads(exc.read().decode("utf-8", errors="replace"))
            except Exception:
                raise ArchicadError(f"HTTP {exc.code} from Archicad") from exc
        except urllib.error.URLError as exc:
            raise ArchicadError(
                f"Cannot reach Archicad at {self.url} ({exc.reason}). "
                "Is Archicad running with a project open?"
            ) from exc
        except TimeoutError as exc:
            raise ArchicadError(f"Archicad timed out after {timeout or self.timeout}s") from exc

    def run(self, name: str, params: dict | None = None, *, tapir: bool = False,
            timeout: float | None = None) -> Any:
        payload = tapir_request(name, params) if tapir else _command_request(name, params)
        response = self.post(payload, timeout)
        if not response.get("succeeded", False):
            error = response.get("error") or {}
            message = error.get("message") or json.dumps(response)[:400]
            raise ArchicadError(message, code=error.get("code"), command=name)
        return response.get("result")

    # -- convenience ----------------------------------------------------
    def is_alive(self, timeout: float = 1.0) -> bool:
        try:
            result = self.run("API.IsAlive", timeout=timeout)
            return bool(isinstance(result, dict) and result.get("isAlive"))
        except ArchicadError:
            return False

    def product_info(self, timeout: float = 3.0) -> dict:
        return self.run("API.GetProductInfo", timeout=timeout) or {}

    def project_info(self, timeout: float = 5.0) -> dict:
        try:
            return self.run("GetProjectInfo", tapir=True, timeout=timeout) or {}
        except ArchicadError:
            return {}

    def tapir_available(self, timeout: float = 5.0) -> bool:
        """Tapir answers ``GetProjectInfo``; if the add-on is missing Archicad
        reports that the add-on command is unknown."""
        try:
            self.run("GetProjectInfo", tapir=True, timeout=timeout)
            return True
        except ArchicadError:
            return False

    def describe(self) -> Instance:
        info = self.product_info()
        instance = Instance(
            port=self.port,
            host=self.host,
            version=info.get("version"),
            build=info.get("buildNumber"),
            language=info.get("languageCode"),
        )
        instance.tapir = self.tapir_available()
        project = self.project_info()
        instance.project_name = project.get("projectName") or project.get("name")
        instance.project_path = project.get("projectPath") or project.get("location")
        if not instance.tapir:
            instance.notes.append(
                "Tapir add-on is not installed for this Archicad: only built-in JSON API commands work."
            )
        return instance


def probe_port(host: str, port: int, timeout: float = 0.6) -> Instance | None:
    client = Archicad(port, host)
    if not client.is_alive(timeout=timeout):
        return None
    try:
        return client.describe()
    except ArchicadError:
        instance = Instance(port=port, host=host)
        instance.notes.append("Answered, but product information was unavailable.")
        return instance


def discover(host: str = DEFAULT_HOST, ports=DEFAULT_PORT_RANGE, workers: int = 12) -> list[Instance]:
    """Find every running Archicad on this machine.

    Archicad listens on 19723 for the first instance and increments for each next
    one. Probing the whole range in parallel keeps the check well under a second.
    """
    with ThreadPoolExecutor(max_workers=min(workers, max(1, len(list(ports))))) as pool:
        found = list(pool.map(lambda p: probe_port(host, p), ports))
    return [instance for instance in found if instance is not None]


def discover_or_none(host: str = DEFAULT_HOST, ports=DEFAULT_PORT_RANGE) -> list[Instance]:
    try:
        return discover(host, ports)
    except Exception:
        return []
