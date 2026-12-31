"""Skills: the extensible documentation directory and its MCP surface."""

from __future__ import annotations

import asyncio
import json

import pytest

from archicad_mcp_hub import router, server, skills
from archicad_mcp_hub.skills import SkillError

EXPECTED = ["ar-working-drawings", "explanatory-note", "interior-design-project",
            "project-documentation"]


class _Text:
    def __init__(self, text):
        self.text = text


def _payload(result):
    data = getattr(result, "structured_content", None)
    if data is not None:
        return data
    return json.loads(result.content[0].text)


def call(name, arguments=None):
    try:
        return _payload(asyncio.run(server.mcp.call_tool(name, arguments or {})))
    except Exception as exc:  # mcp 2.x raises ToolError instead of returning an error result
        return {"error": str(exc)}


# --------------------------------------------------------------------------- #
# Loader
# --------------------------------------------------------------------------- #
def test_bundled_skills_are_found_and_sorted():
    found = skills.load_skills()
    assert [skill.name for skill in found] == EXPECTED
    assert found.errors == []


@pytest.mark.parametrize("name", EXPECTED)
def test_every_skill_has_metadata_content_and_sheet_list(name):
    skill = skills.load_skill(name)
    assert skill.description and len(skill.description) > 40
    assert len(skill.content) > 1000
    assert skill.when_to_use, "the frontmatter must say when to use the skill"
    assert skill.tools, "the frontmatter must name the MCP tools to use"
    assert skill.path.name == "SKILL.md"
    # The body answers the user's question: which sheets, what on them, which schedules.
    lowered = skill.content.lower()
    assert "лист" in lowered or "раздел" in lowered
    assert "спецификац" in lowered or "ведомост" in lowered


def test_checklist_and_reference_are_attached():
    skill = skills.load_skill("ar-working-drawings")
    assert len(skill.checklist["layouts"]) >= 8
    assert all("keywords" in item for item in skill.checklist["layouts"])
    assert "Общие данные" in skill.reference
    assert skill.reference.strip().endswith(("стенами.", "т. д.", "работ.")) or len(skill.reference) > 1000


def test_to_dict_lists_sheets_without_the_full_text():
    data = skills.load_skill("interior-design-project").to_dict()
    assert "content" not in data
    assert len(data["sheets"]) == len(skills.load_skill("interior-design-project").checklist["layouts"])
    assert data["hasReference"] and data["hasChecklist"]
    assert "content" in skills.load_skill("interior-design-project").to_dict(content=True)


def test_a_new_folder_is_a_new_skill(tmp_path):
    """Extensibility: dropping a folder with SKILL.md is all it takes."""
    folder = tmp_path / "landscape-project"
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        "---\n"
        "name: landscape-project\n"
        "description: Genplan and landscaping sheets.\n"
        "when_to_use:\n"
        "  - нужен генплан\n"
        "tools:\n"
        "  - archicad_skills_list\n"
        "---\n"
        "# Генплан\n\n"
        "Планы, разбивочный чертёж, дендроплан.\n",
        encoding="utf-8")
    found = skills.load_skills(tmp_path)
    assert [item.name for item in found] == ["landscape-project"]
    assert found[0].when_to_use == ["нужен генплан"]
    assert found[0].tools == ["archicad_skills_list"]


def test_frontmatter_values_may_be_quoted_and_continued(tmp_path):
    folder = tmp_path / "quoted"
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        "---\n"
        'name: "quoted skill"\n'
        "description: First half\n"
        "  second half\n"
        "---\n"
        "Body\n", encoding="utf-8")
    skill = skills.load_skills(tmp_path)[0]
    assert skill.name == "quoted skill"
    assert skill.description == "First half second half"


@pytest.mark.parametrize("text, message", [
    ("# No frontmatter\n", "must start with"),
    ("---\nname: only\n", "not closed"),
    ("---\ndescription: no name\n---\n", "non-empty 'name'"),
    ("---\nname: x\n---\n", "non-empty 'description'"),
    ("---\n  - orphan item\nname: x\ndescription: y\n---\n", "outside a key"),
    ("---\nname: x\ndescription: y\nlist: one\n  - two\n---\n", "both a value and a list"),
])
def test_broken_frontmatter_names_the_problem(tmp_path, text, message):
    folder = tmp_path / "broken"
    folder.mkdir()
    (folder / "SKILL.md").write_text(text, encoding="utf-8")
    with pytest.raises(SkillError) as caught:
        skills.load_skills(tmp_path)
    assert message in str(caught.value)
    assert "broken:" in str(caught.value)


def test_missing_skill_file_and_bad_json_are_reported(tmp_path):
    (tmp_path / "a-empty").mkdir()
    (tmp_path / "b-badjson").mkdir()
    (tmp_path / "b-badjson" / "SKILL.md").write_text(
        "---\nname: badjson\ndescription: d\n---\nBody\n", encoding="utf-8")
    (tmp_path / "b-badjson" / "checklist.json").write_text("{oops", encoding="utf-8")
    with pytest.raises(SkillError) as caught:  # sorted: the empty folder is reported first
        skills.load_skills(tmp_path)
    assert "SKILL.md not found" in str(caught.value)
    found = skills.load_skills(tmp_path, strict=False)
    assert {item["skill"] for item in found.errors} == {"a-empty", "b-badjson"}
    assert found == []
    (tmp_path / "a-empty").rmdir()
    with pytest.raises(SkillError) as caught:
        skills.load_skills(tmp_path)
    assert "not valid JSON" in str(caught.value)


def test_unknown_skill_suggests_the_closest_name():
    with pytest.raises(SkillError) as caught:
        skills.load_skill("ar-working-drawing")
    message = str(caught.value)
    assert "ar-working-drawings" in message
    assert "Unknown skill" in message
    with pytest.raises(SkillError):
        skills.load_skill("")


def test_index_text_lists_every_skill():
    text = skills.index_text()
    for name in EXPECTED:
        assert f"## {name}" in text
    assert "archicad_skill_read" in text


# --------------------------------------------------------------------------- #
# Audit
# --------------------------------------------------------------------------- #
def test_audit_reports_present_missing_and_coverage():
    skill = skills.load_skill("ar-working-drawings")
    report = skills.audit(
        skill,
        layouts=["Общие данные по рабочим чертежам", "План 1 этажа", "План кровли",
                 "Фасады 1-4", "Разрезы 1-1, 2-2", "Узлы. Фрагменты"],
        items=[{"type": "SectionItem", "name": "Разрез 1-1"},
               {"type": "ElevationItem", "name": "Фасад 1"}],
        project_info={"Объект": "Школа на 300 мест"})
    present = {item["title"] for item in report["layouts"]["present"]}
    missing = {item["title"] for item in report["layouts"]["missing"]}
    assert "Общие данные по рабочим чертежам" in present
    assert "Планы этажей (включая подвал, техэтаж, чердак)" in present
    assert "Спецификации и ведомости" in missing
    assert report["layouts"]["coverage"] == 86  # 6 of 7 required sheets
    assert report["ready"] is False
    assert report["missingDatabases"] == []  # the optional section/elevation item is satisfied
    assert report["scanned"] == {"layouts": 6, "navigatorItems": 2, "projectInfoFields": 1}


def test_audit_is_ready_when_every_required_sheet_exists():
    skill = skills.load_skill("explanatory-note")
    report = skills.audit(skill, layouts=["Общие данные", "Пояснительная записка", "ТЭП"],
                          items=[], project_info={"Шифр": "123-П"})
    assert report["ready"] is True
    assert report["layouts"]["missing"] == []
    assert report["layouts"]["coverage"] == 100
    assert [item["ok"] for item in report["databases"]] == [True]


def test_audit_ignores_the_item_suffix_and_reports_project_info():
    skill = skills.load_skill("interior-design-project")
    report = skills.audit(skill, layouts=["Обмерный план", "Развёртки"],
                          items=[{"type": "InteriorElevationItem", "name": "Гостиная А"},
                                 {"type": "InteriorElevationItem", "name": "Спальня Б"}])
    elevation = next(item for item in report["databases"] if item["id"] == "room-elevations")
    assert elevation["count"] == 2 and elevation["min"] == 4 and elevation["ok"] is False
    assert elevation in report["missingDatabases"]
    assert report["layouts"]["coverage"] < 100


def test_audit_matches_keywords_case_insensitively_and_reports_tips():
    skill = skills.load_skill("ar-working-drawings")
    report = skills.audit(skill, layouts=["ПЛАН КРОВЛИ"], items=[])
    assert [item["title"] for item in report["layouts"]["present"]] == ["План кровли"]
    missing = {item["id"]: item for item in report["layouts"]["missing"]}
    assert missing["general-data"]["tip"].startswith("Общие указания")


# --------------------------------------------------------------------------- #
# MCP surface
# --------------------------------------------------------------------------- #
@pytest.fixture(autouse=True)
def point_tools_at_the_fake(archicad, monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_PORT", str(archicad.port))
    yield
def test_skills_tools_are_registered(archicad):
    names = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
    assert {"archicad_skills_list", "archicad_skill_read", "archicad_skill_audit"} <= names


def test_skills_list_returns_metadata_not_the_full_text(archicad):
    data = call("archicad_skills_list")
    assert data["count"] == 4
    assert [item["name"] for item in data["skills"]] == EXPECTED
    assert data["errors"] == []
    assert all("content" not in item for item in data["skills"])
    interior = next(item for item in data["skills"] if item["name"] == "interior-design-project")
    assert len(interior["sheets"]) >= 18
    assert "archicad_room_elevations" in interior["tools"]


def test_skill_read_returns_body_reference_or_everything(archicad):
    body = call("archicad_skill_read", {"name": "ar-working-drawings"})
    assert body["content"].startswith("# Основной комплект")
    assert "reference" not in body
    reference = call("archicad_skill_read", {"name": "ar-working-drawings", "part": "reference"})
    assert "Общие данные: что писать" in reference["reference"]
    assert "content" not in reference
    everything = call("archicad_skill_read", {"name": "ar-working-drawings", "part": "all"})
    assert everything["checklist"]["layouts"] and everything["reference"]
    bad = call("archicad_skill_read", {"name": "no-such-skill"})
    assert "Unknown skill" in bad["error"] and "ar-working-drawings" in bad["error"]
    assert "Unknown part" in call("archicad_skill_read", {"name": "ar-working-drawings",
                                                         "part": "pdf"})["error"]


def test_skill_audit_reads_the_open_project(archicad):
    data = call("archicad_skill_audit", {"skill": "ar-working-drawings"})
    assert data["skill"] == "ar-working-drawings"
    assert data["scanned"]["layouts"] == 2  # the fake project has two generic sheets
    assert data["ready"] is False
    assert [item["id"] for item in data["layouts"]["missing"]][:2] == ["general-data", "plans"]
    assert data["layouts"]["missing"][0]["matched"] == []
    assert "scanned" in data and data["scanned"]["navigatorItems"] == 0
    unknown = call("archicad_skill_audit", {"skill": "no-such-skill"})
    assert "Unknown skill" in unknown["error"]


def test_skills_are_exposed_as_resources():
    static = {resource.uri for resource in asyncio.run(server.mcp.list_resources())}
    assert "archicad://skills" in static
    templates = {getattr(template, "uri_template", getattr(template, "uriTemplate", ""))
                 for template in asyncio.run(server.mcp.list_resource_templates())}
    assert "archicad://skills/{name}" in templates
    index = asyncio.run(server.mcp.read_resource("archicad://skills"))
    text = index[0].content
    for name in EXPECTED:
        assert name in text
    one = asyncio.run(server.mcp.read_resource("archicad://skills/explanatory-note"))
    body = one[0].content
    assert "# Пояснительная записка" in body
    assert "# Reference" in body


def test_router_answers_a_documentation_question_with_a_skill():
    plan = router.route("какие листы должны быть в комплекте АР")
    assert plan["name"] == "archicad_skills_list"
    assert plan["steps"][0]["tool"] == "archicad_skills_list"
    plan = router.route("что должно быть в дизайн-проекте")
    assert plan["name"] == "archicad_skills_list"
    audit = router.route("проверь комплектность проекта")
    assert audit["name"] == "archicad_skills_list"
    assert any(item["name"] == "archicad_skill_audit" for item in audit["alternatives"])
    assert router.route("сделай красиво")["path"] == "clarify"  # vague stays vague


def test_route_tool_executes_a_skills_step(archicad):
    data = call("archicad_route", {"task": "какие листы в комплекте АР", "execute": True})
    executed = data["result"]["results"][0]
    assert executed["step"]["tool"] == "archicad_skills_list"
    assert executed["result"]["count"] == 4
