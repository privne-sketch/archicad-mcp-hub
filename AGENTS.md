# AGENTS.md

Guidance for coding agents working in this repository.

## What this is

An MCP server for Archicad. It bundles a generated catalogue of every Archicad command
(Tapir + JSON API + native menus) and exposes it through a small set of tools. Read
`docs/ARCHITECTURE.md` before changing `server.py`.

## Commands

```bash
pip install -e ".[dev]"
python -m pytest -q                     # 50 tests, uses tests/fake_archicad.py
python -m archicad_mcp_hub doctor       # environment check
python scripts/build_catalog.py         # regenerate the catalogue from Tapir
python scripts/build_bundle.py          # dist/*.mcpb
```

## Rules

- **Never call a real Archicad in tests.** Use `tests/fake_archicad.py`; it implements the
  JSON API surface the tools rely on.
- **Every write goes through `_check()`** in `server.py`. Do not call `client.run(..., tapir=True)`
  for a write without passing `confirm` through the policy.
- **Tool results must stay small.** Anything that can return thousands of rows goes through
  `_shrink()`.
- **Schemas must stay self-contained.** If you touch `scripts/build_catalog.py`, run
  `tests/test_catalog.py::test_every_schema_reference_resolves_inside_its_own_schema`.
- **Keep the catalogue generated.** `src/archicad_mcp_hub/data/catalog.json` is produced by
  `scripts/build_catalog.py`; do not edit it by hand.
- **Document safety changes** in `docs/SECURITY.md` and in the tool docstring: the model reads
  the docstrings, and they are the only place it learns the rules.

## Adding a tool

1. Add a function in `server.py` decorated with `@tool`.
2. Give it a docstring that states what it does and when to use it — the model reads this.
3. Route writes through `_run_tapir()` so validation, policy, journaling and timing apply.
4. Add a test in `tests/test_server.py` that calls it through `mcp.call_tool`.
