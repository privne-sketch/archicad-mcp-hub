# Скрипты для Tapir: что есть в открытых источниках

Обзор на 25.12.2026. Считал по содержимому репозиториев (списки файлов из архивов
`main`), а не по описаниям — числа ниже можно перепроверить.

Tapir — надстройка ENZYME-APD, добавляющая Archicad сотни JSON-команд. Скрипты для
неё живут в шести местах, и они разные по назначению:

| Где | Что это | Сколько |
|---|---|---:|
| [`archicad-addon/Examples/`](https://github.com/ENZYME-APD/tapir-archicad-automation/tree/main/archicad-addon/Examples) | по одному примеру на каждую команду | **847** |
| [`archicad-addon/Test/Scripts/`](https://github.com/ENZYME-APD/tapir-archicad-automation/tree/main/archicad-addon/Test/Scripts) | сценарии-тесты: реальные задачи, а не одна команда | **170** |
| [`builtin-scripts/`](https://github.com/ENZYME-APD/tapir-archicad-automation/tree/main/builtin-scripts) | встроенные скрипты палитры Tapir | **8** |
| [archicad-api.com/scripts](https://archicad-api.com/scripts/) | маркетплейс: скрипты архитекторов, проверенные перед публикацией | **53** |
| [`ENZYME-APD/enzyme-tapir-scripts`](https://github.com/ENZYME-APD/enzyme-tapir-scripts) | скрипты сообщества ENZYME | **16** |
| [`fabioaugustoarq/tapir-archicad-scripts`](https://github.com/fabioaugustoarq/tapir-archicad-scripts) | бразильская практика: плинтусы, плиты, зоны, рельеф | **16** |
| [`epfabian/archicad-tapir-tools`](https://github.com/epfabian/archicad-tapir-tools) | штриховка насыпи между двумя рёбрами | 1 |
| [`SzamosiMate/multiconn_archicad`](https://github.com/SzamosiMate/multiconn_archicad) | официальный Python-клиент и его примеры | **21** |
| `grasshopper-plugin/` | компоненты Grasshopper (C#) и 7 файлов `.gh`/`.ghx` | 2 356 файлов |

Итого **около 1 130 готовых скриптов** (847 + 170 + 8 + 53 + 16 + 16 + 1 + 21) и 5 туториалов.

---

## 1. Примеры команд — 847 штук

Лежат в `archicad-addon/Examples/<Группа>/<ИмяКоманды>.py`: по файлу на команду,
с docstring-описанием, которое показывается в справке как «Example». Рядом в каждой
группе — `aclib.py`, маленький шим для отправки команд.

| Группа | Примеров | Группа | Примеров |
|---|---:|---|---:|
| Element | 210 | Teamwork | 19 |
| Navigator | 93 | ElementGrouping | 16 |
| Attribute | 72 | IFC | 16 |
| Project | 71 | ScriptUI | 14 |
| Library | 52 | IssueManagement | 12 |
| MEP | 48 | ProjectData | 12 |
| Application | 46 | SolidElementOperation | 12 |
| Analytical | 36 | Keynote | 10 |
| Property | 33 | RevisionManagement | 10 |
| DesignOptions | 31 | GraphicOverride | 5 |
| Favorites | 28 | CustomData | 3 |
| Classification | 20 | | |

Это самый полный источник: если нужна команда, её пример уже написан.

## 2. Встроенные скрипты палитры — 8 штук

`builtin-scripts/` — то, что видит каждый пользователь Tapir в палитре. Написаны на
стандартной библиотеке, окна — tkinter.

| Скрипт | Что делает |
|---|---|
| `AutomaticNumberingBasedOnPolyline.py` | нумерует выбранные элементы в порядке вдоль полилинии (ID по порядку) |
| `BatchPublisher.py` | публикует комплекты Publisher сразу или по расписанию, с приёмом Teamwork-изменений |
| `ComplexElementFinder.py` | ищет «тяжёлые» элементы: контуры с тысячами точек, 3D с лишними полигонами |
| `OrthoWallFinder.py` | находит стены не под 90°/45°, подсвечивает и выбирает их |
| `ProjectHealthCheck.py` | проверка проекта: элементы без ID, дубли зон номеров, неклассифицированные, пустые этажи |
| `PropertyHighlighter.py` | раскрашивает модель по значению свойства, с легендой |
| `SolidOperationExplorer.py` | показывает твердотельные операции, находит потерявшие эффект |
| `UnusedViewCleaner.py` | находит виды, не размещённые на листах и не публикуемые, и раскладывает их по папкам |

Там же `template/TEMPLATE.py` — заготовка своего скрипта с двумя заголовками:
`# /// script` (зависимости для uv) и `# /// tapir` (категория, версии Archicad,
`changes = model | files | read-only`).

## 3. Тестовые скрипты — 170 штук

`archicad-addon/Test/Scripts/` — сценарии, которыми проверяют сам add-on. Они ценнее
примеров, когда нужна **последовательность** команд: `create_walls_from_favorite.py`,
`apply_favorite_to_stairs.py`, `change_gdlparameters.py`, `break_and_delete_hotlinks.py`,
`create_layouts_at_end_of_subset.py`, `create_drawings_with_invalid_source.py`.

## 4. Маркетплейс — 53 скрипта

[archicad-api.com/scripts](https://archicad-api.com/scripts/) — скрипты архитекторов,
каждый проверен и адаптирован под любой офис и язык интерфейса. Ставятся из Archicad:
*Tapir → Script Manager → Marketplace → Install*. У каждого есть ID, версия Tapir,
автор и число скачиваний.

| Категория | Кол-во | Примеры |
|---|---:|---|
| Modeling and geometry | 10 | `MG-10` Zones to Walls and Slabs, `MG-07` Room Finishes from Zones, `MG-05` Place Symbols in Rooms, `MG-06` Reduce Polyline Points |
| Documentation and layouts | 8 | `DL-01` Drawing Status Report, `DL-02` Drawing Title Unifier, `DL-04` Flattened PDF Publisher, `DL-05` PDF per Folder |
| Quality assurance | 8 | `QA-01` Department Adjacency and Travel Check, `QA-03` Escape Travel Distances, `QA-04` Evacuation Simulation (JuPedSim), `QA-07` Wall Clearance, `QA-08` Wheelchair Turning Circle |
| Element data and properties | 6 | `EP-01` Copy Settings to Selection, `EP-02` Curtain Wall Panel Numbering, `EP-03` Door and Window Numbering by Zone, `EP-06` Pen Standard |
| Quantities and scheduling | 6 | `QS-01` Cut and Fill, `QS-02` Distribution Board Schedule, `QS-03` Material Take-Off, `QS-06` Run Lengths |
| Zones and areas | 5 | `ZA-01` Room Acoustics (RT60, C50, D50), `ZA-02` Room Heat Load (EN 12831-1), `ZA-03` Visibility Graph Analysis, `ZA-04` Zone Area Check |
| Classifications and attributes | 3 | `CA-01` Building Material Property Audit, `CA-02` Classification Overview, `CA-03` Template Alignment |
| Import and export | 3 | `IE-01` Property Value Exporter, `IE-02` Property Value Importer, `IE-03` Stories to STL for 3D printing |
| Navigator and views | 1 | `NV-01` Bulk View Renamer |
| Libraries and objects | 1 | `LO-01` Missing Library Parts |
| Utilities | 2 | `UT-01` Story Setup, `UT-02` Tapir Note (поручения в Issues с BCF) |

## 5. Скрипты сообщества

**[`ENZYME-APD/enzyme-tapir-scripts`](https://github.com/ENZYME-APD/enzyme-tapir-scripts) — 16.**
Тепловые карты (`element_heatmap.py`, `column_heatmap.py`, `heatmap_panel.py`,
`clear_highlight.py`), конструктив (`columnOptimisation.py`, `tapered.py`,
`name_grid.py`), модель (`zones-to-walls.py`, `setup-layers.py`), свойства
(`simple_properties.py`, `add_custom_property_ui.py`), `create_elements.py` — создаёт
по одному элементу каждого типа.

**[`fabioaugustoarq/tapir-archicad-scripts`](https://github.com/fabioaugustoarq/tapir-archicad-scripts) — 16.**
Практика бразильского офиса: `criar_zonas_por_paredes.py` (зоны по замкнутым стенам),
`criar_laje_base_por_zonas.py` (плита по зонам на всех этажах), `rea/rodapes.py`
(плинтусы с вычетом дверей), `soleiras_peitoris.py`, `fita_led.py`, `revestimentos.py`,
`numerador.py`, `espacador_cotas.py`, `verificar_angulo_paredes.py`,
`analisar_iluminacao_ventilacao_barbacena.py`, работа с рельефом из DWG
(`modelar_terreno_dwg.py`, `simplificar_malha.py`, `terraplenagem_talude.py`) и
DXF-профили (`dxf_profile_extractor.py`, `automacao_rodapes.py`). Плюс установщик в одну
команду и настройка MCP-сервера.

**[`epfabian/archicad-tapir-tools`](https://github.com/epfabian/archicad-tapir-tools) — 1.**
`embankment.py`: штриховка насыпи между двумя рёбрами, с усечёнными углами, одним
блоком и отменой в один шаг.

## 6. Официальный Python-клиент

[`SzamosiMate/multiconn_archicad`](https://github.com/SzamosiMate/multiconn_archicad)
(`pip install multiconn_archicad`, Python 3.12+) — метод на каждую команду Tapir и
каждую официальную, с проверкой параметров до отправки и типизированными ответами.
В `examples/` — 21 файл: `basic_usage.py`, серия `element_query_*` (schema, discovery,
predicates, evaluation, execution, rows, fields, layers, classifications) и
`multi-palette/` — пример своей палитры.

## 7. Grasshopper

Плагин для Rhino ставится из Rhino Package Manager (пакет `tapir`). В репозитории —
2 356 файлов компонентов на C# и 7 готовых определений в
`sandbox/grasshopper-plugin/Examples/`: `ARCHICAD_API_TUTORIAL.gh`,
`BIMXx_TUTORIAL.gh`, `tAPIr_demo_done.gh`, `tApir_BIMxx_done.gh`, `test tapir.gh`,
`Tapir utility Nodes Explanation.gh`, `tapir_wip_rc1.ghx`.

## 8. Туториалы

`docs/tutorials/` в официальном репозитории — пять пошаговых разборов:
`first-python-script`, `batch-rename-views`, `export-properties-to-excel`,
`number-doors-and-windows-by-zone`, `connect-grasshopper-to-archicad`.

---

## Как запустить чужой скрипт

Палитра Tapir запускает `.py` через uv, сама ставя зависимости из заголовка:

```bash
uv run --script <script>.py --port <порт Archicad>
```

Три способа добавить скрипт в палитру:

1. **Свои** — положить в `Documents/Tapir/custom-scripts` (подпапки читаются на один
   уровень, папки с `_` и `.`, а также `utilities` пропускаются).
2. **Чужой репозиторий или папка** — в `Documents/Tapir/config.json` в `localFolders`
   или `repositories`; там же можно задать шаблоны путей регулярными выражениями.
3. **Маркетплейс** — *Tapir → Script Manager → Marketplace → Install*, без GitHub.

Скрипту передаётся порт того Archicad, из которого его запустили, поэтому он работает
с нужным экземпляром, даже если открыто несколько.

## Вызов из агента

Сервер умеет работать со скриптами напрямую — индекс из 94 отобранных скриптов
(8 встроенных, 53 из маркетплейса, 33 из сообщества) лежит в
`data/tapir_scripts.json` и обновляется командой
`python scripts/build_tapir_scripts_index.py`.

```
Вы:      Пронумеруй двери и окна по зонам.
Агент:   → archicad_scripts_search(query="пронумеровать двери по зонам")
         → archicad_script_read("marketplace:door-window-numbering-by-zone")
         → archicad_script_run("marketplace:door-window-numbering-by-zone")
```

| Инструмент | Зачем |
|---|---|
| `archicad_scripts_search` | найти скрипт по задаче; запрос понимает и русский, и английский |
| `archicad_script_read` | прочитать код и понять, что скрипт меняет, до запуска |
| `archicad_script_run` | выполнить так же, как палитра: `uv run --script <файл> --port <порт>` |
| `archicad_script_install` | положить в `Documents/Tapir/custom-scripts`, чтобы скрипт был в палитре |
| `archicad_tapir_update` | узнать, устарела ли надстройка, и получить ссылки на релиз |

Скрипт запускается с помощниками `utilities/` и `aclib/` на `PYTHONPATH` — теми же,
что палитра кладёт рядом со встроенными скриптами, поэтому импорты вида
`from utilities.archicad import ...` работают и вне Archicad.

Права берутся из заголовка скрипта: `changes = "read-only"` запускается без вопросов,
`model` и `files` требуют подтверждения, как любая другая запись.

## Что это значит для archicad-mcp-hub

- **921 команда** нашего каталога — надмножество того, что используют эти скрипты:
  `archicad_run_command` выполняет любую из них, `archicad_get_command_schema` отдаёт
  схему и пример — тот самый файл из `Examples/`.
- **Скрипт — это готовый сценарий.** Если агенту нужно «пронумеровать двери по зонам»,
  дешевле прочитать `EP-03` из маркетплейса и повторить его вызовы, чем собирать
  последовательность с нуля.
- **Наши сценарии** — в `examples/`: `build_wall_simulation.py` (стена 510 мм),
  `build_house_simulation.py` (дом 20×10 м с листом плана).
- **Скрипты запускаются напрямую:** `archicad_script_run` выполняет их через `uv`
  ровно так, как это делает палитра, с теми же помощниками на `PYTHONPATH`.
- **Если скрипт нужен как инструмент** (без `uv`, без интерпретатора на машине
  агента), его логику переносят в вызовы команд через `archicad_run_command`.

## Источники

- [ENZYME-APD/tapir-archicad-automation](https://github.com/ENZYME-APD/tapir-archicad-automation) — add-on, примеры, встроенные скрипты, туториалы, Grasshopper
- [Справочник команд Tapir](https://enzyme-apd.github.io/tapir-archicad-automation/archicad-addon/)
- [Маркетплейс скриптов](https://archicad-api.com/scripts/)
- [builtin-scripts/README.md](https://github.com/ENZYME-APD/tapir-archicad-automation/blob/main/builtin-scripts/README.md) — как писать скрипты для палитры
- [SzamosiMate/multiconn_archicad](https://github.com/SzamosiMate/multiconn_archicad) — официальный клиент
