# Подключение к ИИ-агентам

Один и тот же сервер подключается к любому MCP-клиенту. Ниже — точные пути и команды для
каждого, плюс то, что обычно идёт не так.

Содержание: [Codex CLI](#codex-cli) · [ChatGPT desktop](#chatgpt-desktop) · [Claude Desktop](#claude-desktop) · [Cursor](#cursor) · [VS Code](#vs-code) · [Windsurf и Gemini](#windsurf-и-gemini) · [Диагностика](#диагностика)

---

## Codex CLI

Codex, расширение Codex для IDE и приложение ChatGPT desktop **читают один файл**:
`~/.codex/config.toml` (Windows: `C:\Users\<имя>\.codex\config.toml`).

Способ 1 — командой:

```bash
codex mcp add archicad -- python -m archicad_mcp_hub
```

Способ 2 — нашей командой, которая пишет то же самое, но с абсолютными путями и таймаутами:

```bash
python -m archicad_mcp_hub setup codex
```

Получится:

```toml
[mcp_servers.archicad]
command = "C:\\Users\\you\\AppData\\Local\\Programs\\Python\\Python312\\python.exe"
args = ["-m", "archicad_mcp_hub"]
startup_timeout_sec = 30
tool_timeout_sec = 180

[mcp_servers.archicad.env]
ARCHICAD_MCP_MODE = "confirm-writes"
ARCHICAD_TIMEOUT = "180"
```

Проверка: запустите `codex`, введите `/mcp` — сервер `archicad` должен быть в списке
со статусем connected, у него 48 инструментов.

`startup_timeout_sec = 30` нужен потому, что сервер при старте загружает каталог из 921 команды
(~7 МБ JSON) — это занимает доли секунды, но на холодном кэше Windows может быть дольше
стандартных 10 секунд.

---

## ChatGPT desktop

Приложение ChatGPT desktop использует ту же конфигурацию, что и Codex (общий «Codex host»),
поэтому после `setup codex` сервер уже доступен. Порядок:

1. `python -m archicad_mcp_hub setup codex` (или `setup chatgpt` — это тот же файл).
2. Полностью перезапустите ChatGPT (не просто закрыть окно).
3. **Settings → MCP servers** — в списке появится `archicad`.
4. В чате наберите `/mcp`, чтобы увидеть подключённые серверы и их инструменты.

Если сервер не появился, добавьте его вручную: **Settings → MCP servers → Add server**:

| Поле | Значение |
|---|---|
| Name | `archicad` |
| Type | `STDIO` |
| Command | абсолютный путь к `python.exe` (или `uv.exe`) |
| Arguments | `-m archicad_mcp_hub` (или `run --directory <путь к репозиторию> archicad-hub`) |

> Путь к Python: `where python` в PowerShell. Путь к uv: `where uv`.

---

## Claude Desktop

```bash
python -m archicad_mcp_hub setup claude
```

Файл: `%APPDATA%\Claude\claude_desktop_config.json` (Windows) или
`~/Library/Application Support/Claude/claude_desktop_config.json` (macOS).

```json
{
  "mcpServers": {
    "archicad": {
      "command": "C:\\Users\\you\\AppData\\Local\\Programs\\Python\\Python312\\python.exe",
      "args": ["-m", "archicad_mcp_hub"],
      "env": { "ARCHICAD_MCP_MODE": "confirm-writes" }
    }
  }
}
```

Альтернатива — установить как расширение из `.mcpb`: соберите бандл
`python scripts/build_bundle.py` и перетащите файл в Settings → Extensions.

---

## Cursor

```bash
python -m archicad_mcp_hub setup cursor
```

`~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "archicad": {
      "command": "python",
      "args": ["-m", "archicad_mcp_hub"],
      "env": { "ARCHICAD_MCP_MODE": "confirm-writes" }
    }
  }
}
```

---

## VS Code

```bash
python -m archicad_mcp_hub setup vscode
```

`%APPDATA%\Code\User\mcp.json`. Обратите внимание: у VS Code другой формат — `servers`, а не
`mcpServers`, и указывается `type`:

```json
{
  "servers": {
    "archicad": {
      "type": "stdio",
      "command": "python",
      "args": ["-m", "archicad_mcp_hub"]
    }
  }
}
```

---

## Windsurf и Gemini

```bash
python -m archicad_mcp_hub setup windsurf   # ~/.codeium/windsurf/mcp_config.json
python -m archicad_mcp_hub setup gemini     # ~/.gemini/settings.json
```

---

## Включение рабочего стола

Инструменты `desktop_*` по умолчанию выключены. Чтобы агент мог делать скриншоты и
управлять мышью, добавьте переменную в блок `env` клиента:

```json
"env": {
  "ARCHICAD_MCP_MODE": "confirm-writes",
  "ARCHICAD_MCP_DESKTOP": "1"
}
```

И поставьте экстра-пакеты: `pip install 'archicad-mcp-hub[desktop]'`.

В `~/.codex/config.toml` это выглядит так:

```toml
[mcp_servers.archicad.env]
ARCHICAD_MCP_MODE = "confirm-writes"
ARCHICAD_MCP_DESKTOP = "1"
```

Перезапустите клиент и спросите: «Можешь ли ты видеть мой экран?» — агент вызовет
`desktop_status` и ответит точно.

## Диагностика

| Симптом | Причина | Решение |
|---|---|---|
| `spawn python ENOENT` | GUI-клиент не наследует PATH shell | укажите абсолютный путь к `python.exe` |
| Сервер запускается, инструментов нет | не установлен пакет `mcp` | `pip install mcp` |
| `startup timeout exceeded` | каталог грузится дольше 10 с | `startup_timeout_sec = 30` |
| `No running Archicad found on ports 19723-19744` | Archicad закрыт или проект не открыт | откройте проект |
| `Tapir add-on is not installed` | надстройка не стоит для этой версии Archicad | поставьте TapirInstaller и перезапустите Archicad |
| `Desktop control is off` | не задан `ARCHICAD_MCP_DESKTOP=1` | добавьте переменную в `env` клиента |
| `Desktop support is not installed` | нет экстра-пакетов | `pip install 'archicad-mcp-hub[desktop]'` |
| `PDF and image output need the 'plan' extra` | нет экстра-пакетов для листов планов | `pip install 'archicad-mcp-hub[plan]'` |
| `pointer is in a corner` | сработала остановка по углу | уберите мышь из угла экрана |
| `blocked: confirm-writes` | так и задумано | агент должен спросить пользователя и повторить с `confirm=true` |
| Ответ обрезан (`_truncated`) | модель большая | сузьте запрос: тип элемента, лимит, меньше полей |
| Два Archicad — «Several instances are running» | не указан порт | передайте `port` или закрепите `ARCHICAD_MCP_PORT` |
| Кодировка русских имён в Windows | консоль в cp1251 | запустите `chcp 65001` или используйте PowerShell 7 |

Полная проверка окружения:

```bash
python -m archicad_mcp_hub doctor
```

Выводит состояние Python, SDK, каталога, меню, Archicad и клиентских конфигов.
