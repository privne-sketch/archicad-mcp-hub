# AGENTS.md

Guidance for coding agents working in this repository.

## What this is

An MCP server for Archicad. It bundles a generated catalogue of every Archicad command
(Tapir + JSON API + native menus) and exposes it through a small set of tools. Read
`docs/ARCHITECTURE.md` before changing `server.py`.

## Commands

```bash
pip install -e ".[dev,plan]"
python -m pytest -q                     # 431 tests, uses tests/fake_archicad.py
python -m archicad_mcp_hub doctor       # environment check
python scripts/build_catalog.py         # regenerate the catalogue from Tapir
python scripts/build_bundle.py          # release/*.mcpb
bash mobile/build.sh                     # APK (SDK + kotlinc); never commit it
```

## Rules

- **Never call a real Archicad in tests.** Use `tests/fake_archicad.py`; it implements the
  JSON API surface the tools rely on.
- **Desktop tools are opt-in.** Never make `desktop_*` act without `ARCHICAD_MCP_DESKTOP=1`;
  never let a click bypass `_desktop_action()`, which applies the policy and the corner stop.
- **Every write goes through `_check()`** in `server.py`. Do not call `client.run(..., tapir=True)`
  for a write without passing `confirm` through the policy.
- **Tool results must stay small.** Anything that can return thousands of rows goes through
  `_shrink()`.
- **Schemas must stay self-contained.** If you touch `scripts/build_catalog.py`, run
  `tests/test_catalog.py::test_every_schema_reference_resolves_inside_its_own_schema`.
- **Keep the catalogue generated.** `src/archicad_mcp_hub/data/catalog.json` is produced by
  `scripts/build_catalog.py`; do not edit it by hand.
- **Plan tools only read.** `archicad_plan_read` and `archicad_plan_draw` never touch the
  project: they read zones and walls and write a file to disk. Keep them out of the policy
  path, but keep the journal record (`_record("plan:read"|"plan:draw", ...)`).
- **Never commit the APK.** `release/*.apk` and `release/*.idsig` are ignored on purpose:
  `tests/test_mobile.py::test_the_app_binary_is_not_shipped` fails if one appears. Build it
  with `bash mobile/build.sh` and hand the file to the phone outside git.
- **The page has two homes.** `mobile/android/app/src/main/assets/demo.html` must stay
  byte-identical to `mobile.page()`: regenerate it after touching `mobile.py`
  (`test_the_page_shipped_with_the_app_is_the_servers_page`).
- **The bridge is a public surface.** Every POST checks `Origin` and content type, the session
  cookie is `HttpOnly; SameSite=Strict` (+`Secure` behind TLS), and every page carries a
  per-response CSP nonce. Keep those checks when adding an endpoint; they are covered in
  `tests/test_mobile.py`.
- **PDF and JPG are optional.** They need `archicad-mcp-hub[plan]` (svglib, reportlab,
  pypdfium2). SVG works without it; anything else must raise `PlanError` with the install
  command rather than a bare ImportError. Tests that need the extra use `@needs_plan`.
- **A script's own header decides its risk.** `archicad_script_run` reads `changes` from the
  `# /// tapir` block; `read-only` runs freely, anything else (or unknown) needs `confirm=true`.
  Never install an add-on from a tool: `archicad_tapir_update` reports versions and links only.
- **The script index is generated.** `data/tapir_scripts.json` comes from
  `scripts/build_tapir_scripts_index.py` (Tapir archive + three community repos); do not edit it
  by hand, and keep downloads on demand - the index stores URLs, not code.
- **Read the skill before documenting.** For a documentation set (АР, ПП 87 sections, пояснительная
  записка, дизайн-проект) read the matching skill first (`archicad_skill_read`), audit the project
  (`archicad_skill_audit`) and only then build the missing sheets. Never invent a sheet list: if no
  skill covers the case, say so instead of guessing. New skills are folders under
  `src/archicad_mcp_hub/skills/` with a `SKILL.md` frontmatter (`name`, `description`); do not
  hard-code a skill list in `server.py`.
- **One layer per sheet, and no overlapping annotations.** Drafting a sheet starts with
  `archicad_drafting_layer(sheet=...)`: labels, hatches, zones, dimensions and area texts of that
  sheet live on `Чертёж · <sheet>`, and the layers of the other sheets are hidden. Before publishing
  run `archicad_collision_check`: texts, labels, areas and dimensions must not overlap, while
  dimension and leader lines may cross. `archicad_publish` refuses to publish a sheet with
  collisions unless `force=true` - keep that default, and do not work around it by moving the
  check into a skill's prose.
- **Route before acting.** For a natural-language task call `archicad_route` first and follow its plan;
  run tool/command steps with `archicad_run_plan`. Use desktop tools only when the router returns
  `desktop` or the API path has failed, and say so. Never invent missing arguments: the plan's
  `needsInput` is what to ask the user (by voice with `archicad_voice_ask`).
- **Voice is a browser bridge, not a model.** `archicad_voice_*` never touches the project:
  `voice.py` talks to `voicebridge.py`, which relays events to an open browser page over SSE.
  `status()` must not start a bridge; `listen/speak/ask` may, and must raise `VoiceError`
  carrying the page URL when no page is connected. Keep spoken questions short.
- **The microphone is chosen in the OS, never claimed by a tool.** `archicad_voice_microphone`
  reads the audio endpoints the system reports (`Get-PnpDevice`, `arecord -l`), matches the one
  that was named and opens the sound settings; it cannot make a device the default, because
  `webkitSpeechRecognition` listens to the system's default input and takes no device id. So the
  page's level meter is the proof, and the note must say which device is expected to hear the room.
  `archicad_voice_handsfree(status)` must not start a bridge; `start/stop` switch the page and
  publish a `continuous` event, and the page that received the event must not post it back.
- **An object is added, not discussed.** `archicad_object_add` does the whole road in one call
  and asks the user exactly one question at the end: does this model fit, or load the next one.
  The project's own library comes first: a basic chair, table, lamp or door is taken from
  Archicad's built-in library (`GetAvailableLibraryParts`) and placed without any download; the
  outside catalogue is used only when nothing in the project fits, or when the user asks for
  `source="external"`. `source="library"` never downloads, and `auto` (the default) walks the
  library's candidates first, then the outside ones, through the same `attempt` counter.
  Outside, the archive is checked before it is downloaded and only the .gsm is kept. Never ask before acting, and never name the model source in the answer - the user asked
  for no such hints; the download is remembered in `~/.archicad-mcp-hub/objects/index.json` and
  in the journal instead. The write commands go through the policy wrapper (`run=`), as everywhere.
- **GOST geometry is public-standard, not plugin-derived.** `gost.py` implements ГОСТ 2.301,
  2.104 and 21.101 from the open standards; the inner graphs of form 3 are a template, so
  never call a sheet normative. `archicad_gost_check_layout` only reports formats and margins.
- **The TV gets a picture, never a free hand.** `archicad_tv_*` may bind the voice bridge to
  `0.0.0.0` (the TV cannot reach localhost) and may execute only view navigation on a remote key
  press - `tv.KEY_ACTIONS` is the whitelist and `test_every_executable_remote_action_is_a_view_command`
  keeps it so. A spoken request from the remote becomes a router plan that the agent confirms;
  never add a key that creates, moves or deletes model elements. Do not put a device's MAC or
  serial number in the repository: it comes from `ARCHICAD_MCP_TV_MAC` or the CLI `--mac`.
- **Finish areas come from the model.** `archicad_finish_schedule` and
  `archicad_surface_quantities` read `GetSurfaceQuantitiesOfElements` and resolve attribute
  GUIDs through `GetSurfaces` / `GetBuildingMaterials`; never type an area by hand. A row is a
  building material × surface pair, and `subtract_coverings=false` is the only way to get the
  whole surface instead of the exposed one.
- **Schedules read, ТЭП writes only what exists.** `archicad_explication` and `archicad_tep` read zones
  through public Tapir commands; `archicad_tep` with write=true fills only Project Info fields that already
  exist and lists the missing ones. `archicad_gost_template` never overwrites zone categories.
- **The phone is a microphone, a chat and a screen - not a second brain.** `mobile.py` serves one
  page (`PAGE` at `/mobile`) that runs in the Android app's WebView and in any phone browser; the
  app adds only `NativeSpeech` and `NativeTts` over the platform's own recognizer and synthesizer,
  and `NativeTts` is what lets the page offer the phone's own voices. Do not build native screens
  and do not add an Android dependency: the page is the client, and a change to it reaches both
  the app and the browser at once. A phrase goes to the agent (`/mobile/chat`, the bridge's
  transcript queue) when an agent is polling and to the router (`/mobile/voice`) when it is not -
  never both, or the phrase is executed twice. Execution happens only through `/mobile/run` with
  the server's policy: never add a phone endpoint that writes to Archicad without `confirm`, and
  never store the server's address in the repository (it is typed once on the phone;
  `ARCHICAD_MCP_PUBLIC_HOST` names it on the server, `archicad_tv_status` reports the URLs).
  The bridge may sit on the public internet, so its pages must never assume a LAN: build the
  TV's URLs from the request's `Host`, and honour `X-Forwarded-Proto`.
- **The door is a code, never a secret in the repository.** `ARCHICAD_MCP_BRIDGE_CODE` or
  `~/.archicad-mcp-hub/bridge.code` sets it; the phone exchanges it for a session cookie
  (`/mobile/login`), and a television with no keyboard gets a single-use pairing link
  (`/mobile/pair`). Everything that can act is behind the door; only `/health` and the pages
  themselves stay open, because otherwise there is nothing to ask for the code. Requests from
  `127.0.0.1` pass without a code: the agent already runs on the machine that owns Archicad.
  Never write a real code into a test, a doc or a fixture - tests pass `code=` to `Bridge`.
- **Voice is the default conversation, typing is a mode.** The page has a «Голос» / «Печатать»
  switch: in voice mode the text box is disabled and the agent's answers are spoken; in typing
  mode the microphone is off and nothing is spoken. Keep both doors in one chat and never send a
  phrase to both `/mobile/chat` and `/mobile/voice`.
- **Document safety changes** in `docs/SECURITY.md` and in the tool docstring: the model reads
  the docstrings, and they are the only place it learns the rules.

## Adding a tool

1. Add a function in `server.py` decorated with `@tool`.
2. Give it a docstring that states what it does and when to use it — the model reads this.
3. Route writes through `_run_tapir()` so validation, policy, journaling and timing apply.
4. Add a test in `tests/test_server.py` that calls it through `mcp.call_tool`.
