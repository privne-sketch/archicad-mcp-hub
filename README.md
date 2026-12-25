# archicad-mcp-hub

[![License: MIT](https://img.shields.io/badge/License-MIT-4c9f70.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776ab.svg)](pyproject.toml)
[![MCP](https://img.shields.io/badge/MCP-stdio%20%7C%20streamable--http-8a6ef6.svg)](https://modelcontextprotocol.io)

MCP-сервер, который отдаёт ИИ-агенту **всё, что умеет Archicad**: 848 команд надстройки Tapir,
73 встроенные команды JSON API и 1252 действия нативных меню — одним набором инструментов.
Работает с **Codex**, **ChatGPT desktop**, Claude Desktop, Cursor, VS Code, Windsurf и Gemini
на обычном персональном компьютере с Windows или macOS.

```
ИИ-агент (Codex / ChatGPT / Claude / Cursor)
        │  MCP (stdio или streamable-http)
        ▼
archicad-mcp-hub ──── каталог: 921 команда + 1252 меню + схемы + примеры
        │  HTTP JSON, порт 19723+
        ▼
Archicad 25–30  ◄── надстройка Tapir (848 команд) + встроенный JSON API (73 команды)
```

---

## Почему этот репозиторий

Существующие решения закрывают каждый свою часть: один сервер отдаёт только 5 инструментов
и заставляет модель искать команды, другой — только 30 «удобных» обёрток и не даёт доступа
к остальному, третий ставит чат-панель, но не подключается к Codex.

`archicad-mcp-hub` собирает всё в одном месте:

| | archicad-mcp-hub | SzamosiMate/tapir-archicad-MCP | joacos/archicad-mcp |
| --- | --- | --- | --- |
| Команд всего | **921 + 1252 меню** | 853 | ~250 |
| Полные JSON-схемы параметров | да (вход и выход) | да | частично |
| Поиск по каталогу | да | да | да |
| Проверка параметров до вызова | да | нет | нет |
| Режимы безопасности | read-only / confirm-writes / full | нет | read-only |
| Журнал изменений и undo | да | нет | да |
| Curated-инструменты | 12 | 0 | ~30 |
| Настройка клиентов одной командой | **Codex, ChatGPT, Claude, Cursor, VS Code, Windsurf, Gemini** | вручную | вручную |

---

## Установка за 4 минуты

Нужны: Archicad 25–30 (Windows/macOS) с открытым проектом, Python 3.10+ и
[надстройка Tapir](https://github.com/ENZYME-APD/tapir-archicad-automation/releases/latest)
(`TapirInstaller_Win.exe` или `TapirInstaller_Mac.zip`, затем перезапустить Archicad).

```bash
git clone https://github.com/privne-sketch/archicad-mcp-hub.git archicad-mcp-hub
cd archicad-mcp-hub
pip install -e .

python -m archicad_mcp_hub doctor      # проверит Python, каталог, Archicad и конфиги
```

### Codex и ChatGPT desktop — один конфиг

Codex CLI, расширение Codex для IDE и приложение ChatGPT desktop читают **один и тот же файл**
`~/.codex/config.toml`. Поэтому одна команда подключает сервер сразу к обоим:

```bash
python -m archicad_mcp_hub setup codex
```

В файле появится:

```toml
[mcp_servers.archicad]
command = "C:\\Users\\you\\.local\\bin\\uv.exe"
args = ["run", "--directory", "C:\\path\\to\\archicad-mcp-hub", "archicad-hub"]
startup_timeout_sec = 30
tool_timeout_sec = 180

[mcp_servers.archicad.env]
ARCHICAD_MCP_MODE = "confirm-writes"
```

Затем перезапустите Codex или ChatGPT. В Codex наберите `/mcp` — сервер `archicad` должен быть
в списке. В ChatGPT desktop: **Settings → MCP servers** — там появится тот же сервер
(при необходимости добавьте вручную: тип **STDIO**, команда и аргументы как выше).

### Остальные клиенты

```bash
python -m archicad_mcp_hub setup claude     # Claude Desktop
python -m archicad_mcp_hub setup cursor     # Cursor
python -m archicad_mcp_hub setup vscode     # VS Code (mcp.json)
python -m archicad_mcp_hub setup all        # все сразу
```

Готовые фрагменты конфигурации лежат в [`clients/`](clients/).

### Другой компьютер без git

```bash
uvx --from git+https://github.com/privne-sketch/archicad-mcp-hub archicad-hub
```

---

## Что умеет агент

21 инструмент, сгруппированный в три слоя.

### 1. Обнаружение

| Инструмент | Что делает |
|---|---|
| `archicad_status` | Запущенные экземпляры Archicad: порт, версия, проект, наличие Tapir, режим безопасности |
| `archicad_search_commands` | Поиск по 921 команде обычными словами: «создать стены», «площадь зоны», «экспорт IFC» |
| `archicad_get_command_schema` | Полная JSON-схема входа и выхода, ссылка на документацию и пример кода |
| `archicad_menu_actions` | Поиск по 1252 нативным пунктам меню (File, Edit, View, Design, …) |

### 2. Универсальный запуск

| Инструмент | Что делает |
|---|---|
| `archicad_run_command` | Любая команда Tapir. Проверяет параметры по схеме **до** отправки, умеет `dry_run` |
| `archicad_run_api` | Любая встроенная команда `API.*` |
| `archicad_run_menu_action` | Нативный пункт меню по id (не зависит от языка интерфейса) |

### 3. Готовые сценарии

| Инструмент | Что делает |
|---|---|
| `archicad_model_summary` | Обзор проекта: этажи, количество элементов по типам, выборка |
| `archicad_list_elements` | Список элементов: GUID, тип, ID, этаж, слой |
| `archicad_quantities` | Ведомость: длина, площадь, объём по типам |
| `archicad_check_model` | Проверка качества: пустые и дублирующиеся ID, элементы без этажа |
| `archicad_create_walls` / `_create_columns` / `_create_slabs` | Создание элементов |
| `archicad_move_elements` | Перемещение и копирование |
| `archicad_set_element_ids` | Присвоение ID, устранение дублей |
| `archicad_delete_elements` | Удаление (только с подтверждением) |
| `archicad_export_ifc` | Экспорт IFC с выбранным транслятором |
| `archicad_publish` | Запуск комплекта Publisher (PDF, DWG, IFC) |
| `archicad_history` / `archicad_undo` | Журнал вызовов и отмена через собственный undo-стек Archicad |

### Как это выглядит в диалоге

```
Вы:      Что сейчас открыто в Archicad?
Агент:   → archicad_status
         Один экземпляр: порт 19723, Archicad 30 (build 3001), проект «Жилой дом»,
         Tapir установлен, 1 284 элемента.

Вы:      Посчитай площадь стен по этажам.
Агент:   → archicad_quantities(element_type="Wall")
         412 стен, 1 208,4 м², объём 362,5 м³.

Вы:      Добавь колонны 400×400 по осям А–В, шаг 6 м.
Агент:   → archicad_get_command_schema("CreateColumns")
         → archicad_run_command(..., dry_run=true)
         Проверка пройдена. Создать 12 колонн? Это изменит модель.
Вы:      Да.
Агент:   → archicad_run_command(..., confirm=true)
```

---

## Безопасность

По умолчанию включён режим `confirm-writes`: чтение выполняется свободно, а любое изменение
требует `confirm=true`, который агент ставит только после согласия пользователя.

| `ARCHICAD_MCP_MODE` | Поведение |
|---|---|
| `read-only` | До Archicad доходят только команды чтения. Модель изменить нельзя. |
| `confirm-writes` *(по умолчанию)* | Изменения — только с `confirm=true`, деструктивные — всегда с подтверждением |
| `full` | Всё выполняется без дополнительных флагов (для контролируемой работы) |

Дополнительно:

- **`dry_run=true`** проверяет параметры по схеме и показывает, что будет отправлено, ничего не меняя.
- **Журнал** `~/.archicad-mcp-hub/journal.jsonl` хранит каждую команду, параметры, длительность и результат.
- **Отмена** — `archicad_undo` использует собственный undo-стек Archicad (меню 769), а не имитацию.
- **Ограничение ответа** — результаты длиннее `ARCHICAD_MCP_MAX_CHARS` (по умолчанию 100 000) обрезаются с пометкой `_truncated`, чтобы не переполнить контекст модели.
- **Только localhost** — сервер не открывает порты наружу; при `streamable-http` он привязывается к `127.0.0.1`.

Риск команды определяется по имени (`CreateWalls` → write, `DeleteElements` → destructive,
`GetAllElements` → read). Это предохранитель, а не гарантия: классификация намеренно
консервативна, и перед сомнительной командой агент всё равно спросит.

---

## Состав репозитория

```
archicad-mcp-hub/
├── src/archicad_mcp_hub/
│   ├── server.py        21 MCP-инструмент
│   ├── catalog.py       загрузка и поиск по каталогу
│   ├── archicad.py      HTTP-клиент, обнаружение экземпляров (порты 19723–19744)
│   ├── policy.py        режимы безопасности
│   ├── journal.py       журнал изменений
│   ├── setup.py         запись конфигураций клиентов
│   ├── doctor.py        диагностика
│   └── data/
│       ├── catalog.json 921 команда со схемами (генерируется)
│       └── menu.json    1252 действия меню
├── scripts/build_catalog.py   генератор каталога из первоисточников
├── clients/              готовые конфиги для каждого клиента
├── docs/
│   ├── COMMANDS.md       полный список команд по группам
│   ├── ARCHITECTURE.md   как устроено и почему
│   ├── SECURITY.md       модель угроз и границы
│   └── RESEARCH.md       разбор семи изученных репозиториев
├── tests/                модульные тесты с фейковым Archicad
├── manifest.json         пакет .mcpb для установки в один клик
└── README.md
```

### Тесты и сборка

```bash
pip install -e ".[dev]"
python -m pytest -q          # 50 тестов, Archicad подменяется фейковым сервером
python scripts/build_bundle.py   # dist/archicad-hub-1.0.0.mcpb — установка в один клик
```

### Обновление каталога

Каталог генерируется из первоисточников, поэтому не устаревает вместе с этим репозиторием:

```bash
python scripts/build_catalog.py --download
```

Скрипт скачивает `docs/commands/*.json` из репозитория Tapir, схлопывает 1729 определений
схем в замыкание для каждой команды и добавляет список команд JSON API.

---

## Ограничения

- Нужен запущенный Archicad с открытым проектом: сервер не создаёт и не открывает файлы сам.
- Archicad работает только на Windows и macOS — на Linux сервер запустится, но не найдёт экземпляр.
- Запись в модель возможна только при установленном Tapir; без него доступны чтение через JSON API.
- Сервер не заменяет экспертизу: он выполняет команды, но не проверяет проект на соответствие
  СП и ГОСТ. Для нормоконтроля используйте профильные сервисы.

---

## Лицензия и благодарности

MIT. Каталог команд и схемы взяты из
[ENZYME-APD/tapir-archicad-automation](https://github.com/ENZYME-APD/tapir-archicad-automation)
(MIT), список команд JSON API — из
[SzamosiMate/multiconn_archicad](https://github.com/SzamosiMate/multiconn_archicad) (MIT),
каталог меню — из
[SzamosiMate/tapir-archicad-MCP](https://github.com/SzamosiMate/tapir-archicad-MCP) (MIT).
Идеи устройства сервера почерпнуты у этих проектов и у
[joacos/archicad-mcp](https://github.com/joacos/archicad-mcp); подробный разбор — в
[`docs/RESEARCH.md`](docs/RESEARCH.md).

Archicad — зарегистрированный товарный знак Graphisoft. Этот проект не связан с Graphisoft.
