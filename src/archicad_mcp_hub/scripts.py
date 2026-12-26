"""Tapir scripts: find one, read it, run it, install it.

Tapir ships more than a thousand scripts - one example per command, eight scripts in
its palette and a marketplace of reviewed ones. Until now an agent could only assemble
commands one by one; this module lets it reuse what already exists:

* :func:`find` searches the bundled index (``data/tapir_scripts.json``, built by
  ``scripts/build_tapir_scripts_index.py``) by task, in any language the summary is
  written in.
* :func:`read` returns a script's code and metadata, so the agent can see what it does
  before running it.
* :func:`run` executes it the way the Tapir palette does - ``uv run --script <file>
  --port <port>`` - and returns stdout, stderr and the exit code.
* :func:`install` copies a script into ``Documents/Tapir/custom-scripts``, where the
  palette lists it.

What a script may change comes from its ``# /// tapir`` header (``changes = read-only``
/ ``model`` / ``files``). The server turns that into a policy risk, so a script that
edits the model needs the same confirmation as any other write.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data" / "tapir_scripts.json"
CACHE_ENV = "ARCHICAD_MCP_SCRIPT_CACHE"
MAX_OUTPUT_CHARS = 20_000


class ScriptError(RuntimeError):
    """A script could not be found, downloaded or run; the message says what to do."""


@dataclass
class Script:
    """One script from the index."""

    id: str
    source: str            # builtin | marketplace | community
    name: str
    file: str
    url: str
    summary: str = ""
    category: str = ""
    tags: list[str] = field(default_factory=list)
    changes: str = "unknown"   # read-only | model | files | unknown
    min_tapir_version: str = ""
    archicad_versions: list[int] = field(default_factory=list)
    license: str = ""
    author: str = ""

    @property
    def risk(self) -> str:
        """Policy risk: only a script that says it changes nothing is free to run."""
        return "read" if self.changes == "read-only" else "write"

    def to_dict(self) -> dict:
        return {
            "id": self.id, "source": self.source, "name": self.name, "file": self.file,
            "summary": self.summary, "category": self.category, "tags": self.tags,
            "changes": self.changes, "risk": self.risk,
            "minTapirVersion": self.min_tapir_version,
            "archicadVersions": self.archicad_versions,
            "license": self.license, "author": self.author, "url": self.url,
        }


_index: list[Script] | None = None


def _load() -> list[Script]:
    global _index
    if _index is None:
        try:
            payload = json.loads(DATA.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ScriptError(f"Script index is unreadable: {exc}. "
                              "Run scripts/build_tapir_scripts_index.py.") from exc
        _index = [Script(
            id=item["id"], source=item["source"], name=item["name"], file=item["file"],
            url=item["url"], summary=item.get("summary", ""),
            category=item.get("category", ""), tags=item.get("tags", []),
            changes=item.get("changes", "unknown"),
            min_tapir_version=item.get("minTapirVersion", ""),
            archicad_versions=item.get("archicadVersions", []),
            license=item.get("license", ""), author=item.get("author", ""),
        ) for item in payload.get("scripts", [])]
    return _index


def counts() -> dict:
    scripts = _load()
    return {"total": len(scripts),
            "builtin": sum(1 for s in scripts if s.source == "builtin"),
            "marketplace": sum(1 for s in scripts if s.source == "marketplace"),
            "community": sum(1 for s in scripts if s.source == "community")}


# The index is written in English, the questions are not. These pairs let a Russian
# query find an English summary; a missing word simply matches nothing.
SYNONYMS: dict[str, tuple[str, ...]] = {
    "дверь": ("door", "doors"), "двери": ("door", "doors"),
    "окно": ("window", "windows"), "окна": ("window", "windows"),
    "стена": ("wall", "walls"), "стены": ("wall", "walls"),
    "зона": ("zone", "zones"), "зоны": ("zone", "zones"), "помещение": ("room", "zone"),
    "площадь": ("area", "areas"), "площади": ("area", "areas"),
    "нумерация": ("number", "numbering", "numbers"), "номер": ("number", "numbering"),
    "проверка": ("check", "checks"), "проверить": ("check", "checks"),
    "лист": ("sheet", "layout", "sheets"), "чертёж": ("drawing", "drawings"),
    "вид": ("view", "views"), "виды": ("view", "views"),
    "свойство": ("property", "properties"), "свойства": ("property", "properties"),
    "классификация": ("classification", "classifications"),
    "элемент": ("element", "elements"), "элементы": ("element", "elements"),
    "слой": ("layer", "layers"), "слои": ("layer", "layers"),
    "материал": ("material", "materials"), "объём": ("volume", "volumes"),
    "объем": ("volume", "volumes"), "размер": ("dimension", "dimensions"),
    "размеры": ("dimension", "dimensions"), "публикация": ("publish", "publisher"),
    "опубликовать": ("publish",), "этаж": ("story", "stories", "storey"),
    "этажи": ("story", "stories", "storey"),
    "освещение": ("lighting", "light"), "вентиляция": ("ventilation",),
    "электрик": ("electrical",), "сантехник": ("plumbing",),
    "кровля": ("roof",), "фундамент": ("foundation", "slab"),
    "территория": ("terrain", "site", "mesh"), "рельеф": ("terrain", "mesh"),
    "спецификация": ("schedule", "quantities"), "ведомость": ("schedule", "quantities"),
    "экспорт": ("export",), "импорт": ("import",),
    "штриховка": ("hatch", "hatching"), "насыпь": ("embankment",),
}


def _tokens(text: str) -> set[str]:
    return {token for token in re.split(r"[^a-zа-яё0-9]+", text.lower()) if len(token) > 1}


def _expand(tokens: Iterable[str]) -> set[str]:
    """Add the English equivalents of Russian words, so either language finds it."""
    expanded: set[str] = set()
    for token in tokens:
        expanded.add(token)
        for equivalent in SYNONYMS.get(token, ()):  # a Russian word may map to many
            expanded.add(equivalent)
            expanded.update(_tokens(equivalent))
    return expanded


def find(query: str = "", source: str = "", limit: int = 20) -> list[dict]:
    """Scripts matching a task, best first.

    Matching is the same idea as the command catalogue: a token that equals a whole
    word of the name scores more than a substring, and a query that matches nothing
    returns the scripts of that source instead of an empty list.
    """
    scripts = [s for s in _load() if not source or s.source == source]
    wanted = _expand(_tokens(query))
    scored: list[tuple[int, Script]] = []
    for script in scripts:
        name_tokens = _tokens(script.name)
        haystack = _tokens(" ".join([script.summary, script.category, " ".join(script.tags)]))
        score = 0
        for token in wanted:
            if token in name_tokens:
                score += 6
            elif any(token in word for word in name_tokens):
                score += 3
            if token in haystack:
                score += 2
            elif any(token in word for word in haystack):
                score += 1
        if query and not score:
            continue
        scored.append((score, script))
    scored.sort(key=lambda pair: (-pair[0], pair[1].name.lower()))
    return [script.to_dict() for _score, script in scored[:max(1, min(int(limit), 100))]]


def get(script_id: str) -> Script:
    for script in _load():
        if script.id == script_id or script.name == script_id or script.id.endswith(":" + script_id):
            return script
    raise ScriptError(f"No script '{script_id}' in the index. "
                      "Call archicad_scripts_search to see what is available.")


# --------------------------------------------------------------------------- #
# Files
# --------------------------------------------------------------------------- #


def cache_dir() -> Path:
    """Where downloaded scripts wait for their next run."""
    default = Path.home() / ".archicad-mcp-hub" / "scripts"
    path = Path(os.environ.get(CACHE_ENV) or default)
    path.mkdir(parents=True, exist_ok=True)
    return path


def custom_scripts_dir() -> Path:
    """Documents/Tapir/custom-scripts - the folder the Tapir palette lists."""
    documents = Path.home() / "Documents"
    if sys.platform == "win32":  # Documents may be redirected
        try:
            import ctypes.wintypes  # noqa: F401

            shell32 = ctypes.OleDLL("shell32")
            buffer = ctypes.create_unicode_buffer(260)
            CSIDL_PERSONAL = 5  # noqa: N806
            SHGFP_TYPE_CURRENT = 0  # noqa: N806
            if shell32.SHGetFolderPathW(None, CSIDL_PERSONAL, None, SHGFP_TYPE_CURRENT,
                                        buffer) == 0:
                documents = Path(buffer.value)
        except Exception:  # noqa: BLE001 - the default is good enough
            pass
    return documents / "Tapir" / "custom-scripts"


def _download(url: str, target: Path) -> Path:
    try:
        from urllib.request import Request, urlopen

        request = Request(url, headers={"User-Agent": "archicad-mcp-hub"})
        with urlopen(request, timeout=60) as response:  # noqa: S310
            data = response.read(2_000_000)  # a script is small; refuse anything else
    except Exception as exc:  # noqa: BLE001
        raise ScriptError(f"Could not download {url}: {exc}") from exc
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def helpers_dir() -> Path | None:
    """The ``utilities`` and ``aclib`` packages the palette puts on PYTHONPATH."""
    try:
        payload = json.loads(DATA.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    urls = payload.get("builtinHelpers") or []
    if not urls:
        return None
    folder = cache_dir() / "_helpers"
    folder.mkdir(parents=True, exist_ok=True)
    for url in urls:
        target = folder / url.rsplit("/builtin-scripts/", 1)[-1]
        if not target.exists():
            try:
                _download(url, target)
            except ScriptError:
                return None
    return folder


def ensure_local(script: Script) -> Path:
    """A local copy of the script: downloaded once, then reused."""
    folder = cache_dir() / script.id.replace(":", "_").replace("/", "_")
    target = folder / script.file
    if target.exists() and target.stat().st_size:
        return target
    return _download(script.url, target)


def header_of(source: str) -> dict:
    """The ``# /// tapir`` block of a script: category, what it changes, requirements."""
    block = re.search(r"^#\s*///\s*tapir\s*\n(.*?)^#\s*///", source, re.S | re.M)
    result: dict = {}
    if not block:
        return result
    for line in block.group(1).splitlines():
        match = re.match(r"^#\s*([a-zA-Z-]+)\s*=\s*(.+?)\s*$", line)
        if match:
            result[match.group(1)] = match.group(2).strip('"')
    return result


def read(script_id: str, max_chars: int = MAX_OUTPUT_CHARS) -> dict:
    """Metadata plus the code, so the agent can judge a script before running it."""
    script = get(script_id)
    path = ensure_local(script)
    code = path.read_text(encoding="utf-8", errors="replace")
    header = header_of(code)
    if header.get("changes"):
        script.changes = header["changes"]
    truncated = len(code) > max_chars
    return {
        **script.to_dict(),
        "path": str(path),
        "size": len(code),
        "truncated": truncated,
        "code": code[:max_chars],
        "note": ("The Tapir palette runs this file with: uv run --script <file> --port <port>"
                 if not truncated else "Code truncated; read the file at 'path' for the rest."),
    }


def install(script_id: str, destination: Path | None = None) -> dict:
    """Copy a script into Documents/Tapir/custom-scripts so the palette lists it."""
    script = get(script_id)
    source = ensure_local(script)
    target_dir = destination or custom_scripts_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / script.file
    shutil.copyfile(source, target)
    return {"id": script.id, "name": script.name, "path": str(target),
            "folder": str(target_dir),
            "note": "Reload scripts in the Tapir palette (Tapir > Reload scripts) to see it."}


# --------------------------------------------------------------------------- #
# Running
# --------------------------------------------------------------------------- #

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def default_runner(argv: Sequence[str], timeout: int,
                   env: dict | None = None) -> subprocess.CompletedProcess[str]:
    """``uv run --script <file> --port <port>``, the way the palette runs a script."""
    try:
        return subprocess.run(  # noqa: S603 - argv is built here from the index
            list(argv), capture_output=True, text=True, timeout=timeout, check=False,
            env=env or None)
    except FileNotFoundError as exc:  # uv is not installed
        raise ScriptError(
            f"'{argv[0]}' is not installed. Install uv (https://docs.astral.sh/uv/) or "
            "set ARCHICAD_MCP_SCRIPT_RUNNER to a Python interpreter."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise ScriptError(f"Script did not finish in {timeout} s and was stopped.") from exc


def runner_command(script_path: Path, port: int) -> list[str]:
    override = os.environ.get("ARCHICAD_MCP_SCRIPT_RUNNER")
    if override:
        return [override, str(script_path), "--port", str(port)]
    return ["uv", "run", "--script", str(script_path), "--port", str(port)]


def run(script_id: str, args: Sequence[str] = (), port: int = 19723, timeout: int = 300,
        runner: Runner | None = None) -> dict:
    """Run a Tapir script against a running Archicad and report what it printed."""
    script = get(script_id)
    path = ensure_local(script)
    source = path.read_text(encoding="utf-8", errors="replace")
    header = header_of(source)
    if header.get("changes"):
        script.changes = header["changes"]

    argv = runner_command(path, port) + [str(arg) for arg in args]
    env = dict(os.environ)
    helpers = helpers_dir()
    if helpers:  # the scripts import utilities and aclib from the palette's folder
        env["PYTHONPATH"] = str(helpers) + (os.pathsep + env["PYTHONPATH"]
                                            if env.get("PYTHONPATH") else "")
    started = time.perf_counter()
    try:
        completed = (runner or default_runner)(argv, max(10, min(int(timeout), 900)), env)
    except FileNotFoundError as exc:
        raise ScriptError(
            f"'{argv[0]}' is not installed. Install uv (https://docs.astral.sh/uv/) or "
            "set ARCHICAD_MCP_SCRIPT_RUNNER to a Python interpreter."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise ScriptError(f"Script did not finish in {timeout} s and was stopped.") from exc
    duration = int((time.perf_counter() - started) * 1000)

    def clip(text: str) -> str:
        text = text or ""
        return text if len(text) <= MAX_OUTPUT_CHARS else (
            text[:MAX_OUTPUT_CHARS] + f"\n… truncated, {len(text)} characters in total")

    return {
        "id": script.id, "name": script.name, "changes": script.changes,
        "exitCode": completed.returncode, "durationMs": duration,
        "command": " ".join(argv),
        "stdout": clip(completed.stdout), "stderr": clip(completed.stderr),
        "ok": completed.returncode == 0,
    }

# --------------------------------------------------------------------------- #
# The add-on itself
# --------------------------------------------------------------------------- #

RELEASES = "https://api.github.com/repos/ENZYME-APD/tapir-archicad-automation/releases/latest"
_latest: dict | None = None


def latest_release() -> dict:
    """The newest Tapir add-on release: version, date and where to download it."""
    global _latest
    if _latest is not None:
        return _latest
    try:
        from urllib.request import Request, urlopen

        request = Request(RELEASES, headers={"User-Agent": "archicad-mcp-hub",
                                             "Accept": "application/vnd.github+json"})
        with urlopen(request, timeout=20) as response:  # noqa: S310
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - no network must not break the tool
        raise ScriptError(f"Could not read the Tapir release list: {exc}") from exc
    assets = [{"name": a.get("name", ""), "size": a.get("size", 0),
               "url": a.get("browser_download_url", "")}
              for a in payload.get("assets", []) if a.get("browser_download_url")]
    _latest = {"version": payload.get("tag_name", ""), "publishedAt": payload.get("published_at", ""),
               "url": payload.get("html_url", ""), "assets": assets}
    return _latest
