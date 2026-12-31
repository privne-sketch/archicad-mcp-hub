"""Project skills: what a complete design project consists of.

A *skill* is a folder with a ``SKILL.md`` file::

    skills/
      ar-working-drawings/
        SKILL.md          frontmatter (name, description) + body with the sheet list
        checklist.json    optional machine-readable list of sheets to audit a project
        reference.md      optional long reference, read on demand

Adding a folder adds a skill: :func:`load_skills` scans the directory, nothing has to be
registered by hand. The folder name is used when ``name`` is missing from the frontmatter.

The frontmatter is a small subset of YAML — ``key: value`` and ``key:`` followed by
``- item`` lines — so the package does not need a YAML dependency. Parse errors raise
:class:`SkillError` instead of being swallowed: a broken skill should be noticed by its author,
not silently skipped.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SKILLS_DIR = Path(__file__).resolve().parent
SKILL_FILE = "SKILL.md"
CHECKLIST_FILE = "checklist.json"
REFERENCE_FILE = "reference.md"


class SkillError(ValueError):
    """A skill folder is malformed or the requested skill does not exist."""


class Skills(list):
    """List of skills with an ``errors`` attribute: folders skipped in non-strict mode."""

    errors: list[dict[str, str]] = []


@dataclass(frozen=True)
class Skill:
    """One skill: metadata, the full SKILL.md text and its optional attachments."""

    name: str
    description: str
    path: Path
    content: str
    when_to_use: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    checklist: dict[str, Any] = field(default_factory=dict)
    reference: str = ""

    def to_dict(self, *, content: bool = False) -> dict[str, Any]:
        """Metadata for a listing; ``content=True`` adds the full text."""
        data = {
            "name": self.name,
            "description": self.description,
            "path": str(self.path),
            "whenToUse": self.when_to_use,
            "tools": self.tools,
            "sheets": [item.get("title", item.get("id", "")) for item in self.checklist.get("layouts", [])],
            "hasChecklist": bool(self.checklist),
            "hasReference": bool(self.reference),
        }
        if content:
            data["content"] = self.content
            if self.reference:
                data["reference"] = self.reference
        return data


def _parse_scalar(text: str) -> str:
    value = text.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Split ``---`` frontmatter from the body; lists are ``key:`` plus ``- item`` lines."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise SkillError("SKILL.md must start with '---' frontmatter")
    data: dict[str, Any] = {}
    current: str | None = None
    end = None
    for index in range(1, len(lines)):
        line = lines[index]
        if line.strip() == "---":
            end = index
            break
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith((" ", "\t")) and line.lstrip().startswith("- "):
            if current is None:
                raise SkillError(f"list item outside a key: {line.strip()!r}")
            values = data.setdefault(current, [])
            if isinstance(values, str) and not values:
                values = data[current] = []  # "key:" with the items on the following lines
            if not isinstance(values, list):
                raise SkillError(f"key {current!r} is both a value and a list")
            values.append(_parse_scalar(line.lstrip()[2:]))
            continue
        if line.startswith((" ", "\t")):
            if current is None:
                raise SkillError(f"unexpected indented line: {line.strip()!r}")
            previous = data[current]
            data[current] = f"{previous} {_parse_scalar(line)}"
            continue
        if ":" not in line:
            raise SkillError(f"expected 'key: value', got {line.strip()!r}")
        key, _, value = line.partition(":")
        current = key.strip()
        data[current] = _parse_scalar(value)
    if end is None:
        raise SkillError("frontmatter is not closed with a second '---'")
    if not isinstance(data.get("name"), str) or not data["name"]:
        raise SkillError("frontmatter needs a non-empty 'name'")
    if not isinstance(data.get("description"), str) or not data["description"]:
        raise SkillError("frontmatter needs a non-empty 'description'")
    for key in ("when_to_use", "tools"):
        value = data.get(key, [])
        data[key] = [str(item) for item in value] if isinstance(value, list) else [str(value)]
    return data, "\n".join(lines[end + 1:]).strip()


def _load_one(directory: Path) -> Skill:
    path = directory / SKILL_FILE
    if not path.is_file():
        raise SkillError(f"{directory.name}: {SKILL_FILE} not found")
    try:
        meta, content = parse_frontmatter(path.read_text(encoding="utf-8"))
    except SkillError as exc:
        raise SkillError(f"{directory.name}: {exc}") from exc
    checklist: dict[str, Any] = {}
    checklist_path = directory / CHECKLIST_FILE
    if checklist_path.is_file():
        try:
            checklist = json.loads(checklist_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SkillError(f"{directory.name}: {CHECKLIST_FILE} is not valid JSON: {exc}") from exc
        if not isinstance(checklist, dict):
            raise SkillError(f"{directory.name}: {CHECKLIST_FILE} must be an object")
    reference_path = directory / REFERENCE_FILE
    reference = ""
    if reference_path.is_file():
        reference = reference_path.read_text(encoding="utf-8").strip()
    return Skill(
        name=meta["name"],
        description=meta["description"],
        path=path,
        content=content,
        when_to_use=meta["when_to_use"],
        tools=meta["tools"],
        checklist=checklist,
        reference=reference,
    )


def load_skills(directory: Path | str | None = None, *, strict: bool = True) -> Skills:
    """Every skill in ``directory`` (default: the packaged ``skills`` folder), sorted by name.

    With ``strict`` a malformed folder raises :class:`SkillError`; otherwise the broken folders
    are reported in the result's ``errors`` attribute and the healthy ones are still returned.
    """
    root = Path(directory) if directory is not None else SKILLS_DIR
    if not root.is_dir():
        raise SkillError(f"skills directory not found: {root}")
    skills: Skills = Skills()
    errors: list[dict[str, str]] = []
    skills.errors = errors
    for folder in sorted(root.iterdir()):
        if not folder.is_dir() or folder.name.startswith((".", "_")):
            continue
        try:
            skills.append(_load_one(folder))
        except SkillError as exc:
            if strict:
                raise
            errors.append({"skill": folder.name, "error": str(exc)})
    skills.sort(key=lambda item: item.name)
    return skills


def load_skill(name: str, directory: Path | str | None = None) -> Skill:
    """One skill by name (or folder name); unknown names get the closest suggestion."""
    import difflib

    skills = load_skills(directory, strict=False)
    for skill in skills:
        if skill.name == name or skill.path.parent.name == name:
            return skill
    known = [item.name for item in skills]
    close = difflib.get_close_matches(str(name), known, n=1, cutoff=0.5)
    hint = f" Did you mean '{close[0]}'?" if close else ""
    raise SkillError(f"Unknown skill '{name}'.{hint} Available: {', '.join(known) or 'none'}")


# --------------------------------------------------------------------------- #
# Audit: does the open project have the sheets the skill asks for?
# --------------------------------------------------------------------------- #
def _match(needle: str, haystack: str) -> bool:
    needle = needle.casefold().strip()
    haystack = haystack.casefold()
    return bool(needle) and needle in haystack


def _type_key(value: Any) -> str:
    """Navigator item type without the Item suffix: SectionItem -> section."""
    text = str(value).casefold()
    return text[:-4] if text.endswith("item") else text


def flatten_items(tree: dict | list | None, out: list[dict[str, str]] | None = None) -> list[dict[str, str]]:
    """Flatten a GetNavigatorItemTree answer into [{type, name}] pairs."""
    out = [] if out is None else out
    items = [tree] if isinstance(tree, dict) else list(tree or [])
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("navigatorItem"):  # array items wrap the real object
            item = item["navigatorItem"]
        if item.get("name") or item.get("type"):
            out.append({"type": str(item.get("type", "")), "name": str(item.get("name", ""))})
        for child in item.get("children") or []:
            flatten_items(child, out)
    return out


def audit(skill: Skill, layouts: list[str] | None = None,
          items: list[dict[str, str]] | None = None,
          project_info: dict[str, str] | None = None) -> dict[str, Any]:
    """Compare a skill's ``checklist.json`` with the sheets that exist in a project.

    ``layouts`` are layout names, ``items`` are navigator items as ``{type, name}``, and
    ``project_info`` maps Project Info field names to values. Keywords in the checklist are
    matched as substrings, case-insensitively, so «План этажей 1» satisfies the keyword «план».
    """
    layouts = [str(name) for name in (layouts or [])]
    items = list(items or [])
    project_info = dict(project_info or {})
    entries = (skill.checklist or {}).get("layouts", [])
    # A sheet belongs to the entry whose keyword fits best: «план» must not claim
    # «План кровли» when the roof entry has the longer keyword «кровл».
    claimed: dict[int, tuple[int, int]] = {}
    for entry_index, entry in enumerate(entries):
        keywords = [str(word) for word in entry.get("keywords") or []] or [str(entry.get("title", ""))]
        for word in keywords:
            for layout_index, name in enumerate(layouts):
                if _match(word, name):
                    rank = (len(word), -entry_index)
                    if layout_index not in claimed or rank > claimed[layout_index]:
                        claimed[layout_index] = rank
    present, missing, optional = [], [], []
    for entry_index, entry in enumerate(entries):
        title = str(entry.get("title", entry.get("id", "")))
        hits = [layouts[layout_index] for layout_index, (_, owner) in claimed.items()
                if owner == -entry_index]
        record = {"id": entry.get("id", ""), "title": title,
                  "required": bool(entry.get("required")), "matched": hits,
                  "tip": entry.get("tip", "")}
        if hits:
            present.append(record)
        elif entry.get("required"):
            missing.append(record)
        else:
            optional.append(record)

    database_report = []
    for entry in (skill.checklist or {}).get("databases", []):
        title = str(entry.get("title", entry.get("id", "")))
        record: dict[str, Any] = {"id": entry.get("id", ""), "title": title,
                                  "required": bool(entry.get("required"))}
        if entry.get("project_info"):
            keys = [key for key in project_info if project_info[key] not in (None, "")]
            record["fields"] = len(project_info)
            record["filled"] = len(keys)
            record["ok"] = bool(keys) or not entry.get("required")
        else:
            # Navigator types carry an Item suffix (SectionItem, ElevationItem ...), the
            # checklist usually names the element type: compare without it.
            types = {_type_key(value) for value in entry.get("types") or []}
            found = [item for item in items
                     if not types or _type_key(item.get("type", "")) in types]
            record["count"] = len(found)
            record["min"] = entry.get("min", 1)
            record["ok"] = len(found) >= int(entry.get("min", 1))
        database_report.append(record)

    required_total = len(missing) + len(present)
    coverage = round(len(present) / required_total * 100) if required_total else 100.0
    missing_databases = [record for record in database_report if record["required"] and not record["ok"]]
    return {
        "skill": skill.name,
        "title": (skill.checklist or {}).get("title", skill.name),
        "layouts": {"present": present, "missing": missing, "optionalMissing": optional,
                    "coverage": coverage},
        "databases": database_report,
        "missingDatabases": missing_databases,
        "ready": not missing and not missing_databases,
        "scanned": {"layouts": len(layouts), "navigatorItems": len(items),
                    "projectInfoFields": len(project_info)},
        "note": None if not missing else (
            "Add the missing sheets or documents; every checklist entry has a tip explaining "
            "what belongs on that sheet.")
    }


def index_text(skills: list[Skill] | None = None) -> str:
    """Human-readable index of the skills, used by the ``archicad://skills`` resource."""
    skills = skills if skills is not None else load_skills()
    lines = ["# Skills: what a complete project consists of", "",
             "Read a skill with `archicad_skill_read` (or the resource archicad://skills/<name>),",
             "then audit the open project with `archicad_skill_audit`.", ""]
    for skill in skills:
        lines.append(f"## {skill.name}")
        lines.append("")
        lines.append(skill.description)
        if skill.when_to_use:
            lines.append("")
            lines.append("Use it when:")
            for item in skill.when_to_use:
                lines.append(f"- {item}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


__all__ = [
    "CHECKLIST_FILE",
    "REFERENCE_FILE",
    "SKILL_FILE",
    "SKILLS_DIR",
    "Skill",
    "SkillError",
    "Skills",
    "audit",
    "flatten_items",
    "index_text",
    "load_skill",
    "load_skills",
    "parse_frontmatter",
]
