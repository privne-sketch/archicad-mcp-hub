# Client configuration snippets

Ready-made configuration for each MCP client. The `archicad-hub setup <client>` command
writes the same content into the real file on your machine, with absolute paths and a
`.bak` backup of whatever was there before.

| File | Client | Real path |
|---|---|---|
| `codex-config.toml` | Codex CLI, Codex IDE extension, **ChatGPT desktop** | `~/.codex/config.toml` |
| `claude_desktop_config.json` | Claude Desktop | `%APPDATA%\Claude\claude_desktop_config.json` |
| `cursor-mcp.json` | Cursor | `~/.cursor/mcp.json` |
| `vscode-mcp.json` | VS Code | `%APPDATA%\Code\User\mcp.json` |
| `windsurf-mcp.json` | Windsurf | `~/.codeium/windsurf/mcp_config.json` |
| `gemini-settings.json` | Gemini CLI | `~/.gemini/settings.json` |

Replace `python` with an absolute path if the client is a GUI application: GUI clients do
not inherit the shell `PATH`, which is the most common cause of `spawn python ENOENT`.
