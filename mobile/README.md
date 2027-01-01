# Приложение для смартфона

Телефон в той же сети — микрофон с экраном: слышит команду, показывает план и спрашивает
«выполнить?». Думает по-прежнему компьютер с Archicad и агентом.

- `android/` — Gradle-проект приложения (Kotlin, `minSdk 24`, без единой зависимости).
- `build.sh` — та же сборка без Gradle: JDK + kotlinc + Android SDK → `release/archicad-hub-1.0-debug.apk`.
- Страница, которую открывает приложение, живёт в `src/archicad_mcp_hub/mobile.py`
  (`PAGE`, мост `/mobile`), поэтому работает и в браузере телефона.

Подробности — в [`docs/ANDROID.md`](../docs/ANDROID.md).
