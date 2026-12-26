"""Catalogue: coverage, schema integrity and search quality."""

from __future__ import annotations

import json

from archicad_mcp_hub.catalog import default_catalog


def _walk(node, refs):
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str):
            refs.append(ref)
        for value in node.values():
            _walk(value, refs)
    elif isinstance(node, list):
        for value in node:
            _walk(value, refs)


def test_catalog_covers_tapir_and_json_api():
    catalog = default_catalog()
    summary = catalog.summary()
    assert summary["total"] >= 900
    assert summary["tapir"] >= 800
    assert summary["jsonApi"] >= 70
    assert summary["groups"] >= 25


def test_every_command_has_the_essentials():
    catalog = default_catalog()
    for command in catalog.commands:
        assert command.name
        assert command.group
        assert command.risk in ("read", "write", "destructive", "unknown")


def test_every_schema_reference_resolves_inside_its_own_schema():
    """A schema sent to an MCP client must be self-contained."""
    catalog = default_catalog()
    problems = []
    for command in catalog.commands:
        for schema in (command.input_schema, command.output_schema):
            if not schema:
                continue
            refs: list[str] = []
            _walk(schema, refs)
            local = set(schema.get("$defs", {}))
            for ref in refs:
                if not ref.startswith("#/$defs/") or ref[len("#/$defs/"):] not in local:
                    problems.append((command.name, ref))
    assert not problems, problems[:10]


def test_schemas_are_valid_json_schema_documents():
    catalog = default_catalog()
    for command in catalog.commands:
        for schema in (command.input_schema, command.output_schema):
            if schema:
                # Either a concrete type or a composition keyword must be present.
                assert "type" in schema or any(
                    key in schema for key in ("allOf", "anyOf", "oneOf", "$ref", "enum")
                )


def test_search_finds_the_obvious_command():
    catalog = default_catalog()
    assert catalog.search("create wall", limit=1)[0].name == "CreateWalls"
    assert catalog.search("create column", limit=1)[0].name == "CreateColumns"
    assert catalog.search("publish pdf", limit=1)[0].name == "PublishPublisherSet"
    assert catalog.search("get selected", limit=1)[0].name == "GetSelectedElements"


def test_search_handles_plurals_and_camel_case():
    catalog = default_catalog()
    names = [c.name for c in catalog.search("walls", limit=5)]
    assert any("Wall" in name for name in names)
    names = [c.name for c in catalog.search("zone area", limit=8)]
    assert any("Zone" in name for name in names)


def test_search_returns_nothing_for_nonsense():
    assert default_catalog().search("quantum flux capacitor", limit=5) == []


def test_lookup_accepts_namespace_prefixes():
    catalog = default_catalog()
    assert catalog.get("CreateWalls").name == "CreateWalls"
    assert catalog.get("TapirCommand.CreateWalls").name == "CreateWalls"
    assert catalog.get("API.GetAllElements").namespace == "JSON API"
    assert catalog.get("Nope") is None


def test_group_listing_is_complete():
    catalog = default_catalog()
    groups = catalog.groups()
    assert "Element Commands" in groups
    total = sum(groups.values())
    assert total == len(catalog.commands)


def test_risk_classification_is_sane():
    catalog = default_catalog()
    assert catalog.get("GetAllElements").risk == "read"
    assert catalog.get("CreateWalls").risk == "write"
    assert catalog.get("DeleteElements").risk == "destructive"
    assert catalog.get("PublishPublisherSet").risk == "write"


def test_catalog_file_is_loadable_and_not_huge():
    from importlib.resources import files
    raw = files("archicad_mcp_hub").joinpath("data/catalog.json").read_text(encoding="utf-8")
    data = json.loads(raw)
    assert data["counts"]["total"] == len(data["commands"])
    assert len(raw) < 20_000_000


def test_plural_normalisation_handles_es_correctly():
    """"composites" must normalise to "composite", not "composit".

    This was a real defect: the naive "es" stripping broke every search for a word
    whose plural takes a plain "s", such as composites, attributes and surfaces.
    """
    from archicad_mcp_hub.catalog import _singular

    assert _singular("composites") == "composite"
    assert _singular("attributes") == "attribute"
    assert _singular("surfaces") == "surface"
    assert _singular("walls") == "wall"
    assert _singular("properties") == "property"
    assert _singular("stories") == "story"
    # Words that really do take "es" keep their stem.
    assert _singular("boxes") == "box"
    assert _singular("matches") == "match"
    assert _singular("statuses") == "status"


def test_search_finds_create_composites_for_a_layered_wall_query():
    catalog = default_catalog()
    names = [c.name for c in catalog.search("composite skin", limit=5)]
    assert names[0] == "CreateComposites"
