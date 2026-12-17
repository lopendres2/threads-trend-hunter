# RELEASE.md — подготовка релиза и комплектация

Дата среза: **2026-12-17**. HEAD: `546e1e2` (Stage 6.9.5) + документация
Stage 6.10. Проект не содержит готовой сборки исполняемого приложения
(standalone); поставка выполняется из исходников через Python.

## 1. Требования к окружению

- Python `>=3.11` (проверено на 3.11.2).
- `venv`/`pip` для установки зависимостей.
- Системный keyring (Secret Service/KWallet на Linux, Keychain на macOS,
  Credential Manager на Windows) — желателен для постоянного хранения токенов.
  Если keyring недоступен, секрет хранится только в памяти до закрытия
  приложения с явным предупреждением.
- Сеть нужна только для установки зависимостей, OAuth/Threads API и OpenAI.
  Демо-режим, локальная генерация и локальный анализ работают офлайн.

Зависимости (`requirements.txt` / `pyproject.toml`):

- `PySide6>=6.7`
- `SQLAlchemy>=2.0`
- `APScheduler>=3.10,<4`
- `openai>=1.40`
- `keyring>=25`
- `requests>=2.32`

Неиспользуемая ранее зависимость `pandas` удалена из обоих файлов.
`pytest`/`pytest-qt` остаются необязательными dev-зависимостями; тесты
проекта написаны на стандартном `unittest`.

## 2. Установка на чистый компьютер

```bash
git clone https://github.com/lopendres2/threads-trend-hunter.git
cd threads-trend-hunter
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt
python run.py
```

Другой вариант установки:

```bash
pip install .
threads-trend-hunter
```

или без установки пакета:

```bash
python -m threads_trend_hunter
```

Каталог `.venv/` из рабочей копии не входит в поставку; на чистом компьютере
его нужно создать заново.

## 3. Конфигурация и пользовательские данные

Каталог данных определяется `AppConfig`:

- Linux: `~/.local/share/threads-trend-hunter/`
- macOS: `~/Library/Application Support/threads-trend-hunter/`
- Windows: `%APPDATA%\threads-trend-hunter\`
- переопределение: `TTH_DATA_DIR=/path/to/data`

Внутри создаются:

- `trend_hunter.db` — SQLite (WAL, foreign keys, synchronous=NORMAL);
- `logs/app.log` — ротируемый лог (2 МБ × 5) + буфер для UI;
- `backups/` — резервные копии `trend_hunter_<label>_<timestamp>.db`.

При первом запуске `create_context()` создаёт каталоги, схему БД и включает
демо-режим (`demo_mode=True`), заполняет демо-аккаунт, 15 демо-трендов и
стартовый анализ. Ключи API не требуются. Если каталог недоступен или БД
повреждена, `app.py` показывает сообщение об ошибке и завершает запуск с кодом
1; ошибка пишется в лог, если логирование уже успело инициализироваться.

## 4. Настройка API и OAuth без раскрытия секретов

1. Создайте Threads-приложение в Meta for Developers.
2. Добавьте redirect URI `http://127.0.0.1:8765/callback`.
3. Права: `threads_basic`, `threads_content_publish`,
   `threads_manage_insights`, `threads_keyword_search` (требует App Review).
4. В **Settings → Аккаунт Threads** вставьте long-lived token либо пройдите
   OAuth, указав App ID и App Secret. App Secret используется только для
   обмена authorization code и не сохраняется; access token сохраняется в
   keyring (или в памяти с предупреждением).
5. Для OpenAI/совместимого API ключ задаётся в **Settings → AI** и хранится в
   keyring; модель и base URL — в SQLite.

Переменные окружения (только как резервный/автоматизированный вариант):
`THREADS_ACCESS_TOKEN`, `THREADS_APP_ID`, `THREADS_APP_SECRET`,
`OPENAI_API_KEY` (или `LLM_API_KEY`). Сохранённое в keyring/памяти значение
имеет приоритет над ENV; приложение не изменяет переменные окружения.

Правила безопасности:

- не записывать секреты в `.env`, SQLite, README, документацию, логи и git;
- сообщения об ошибках API/AI/Worker очищаются `redact_secrets()` по шаблонам и
  по фактическим значениям секретов; это покрыто тестами
  `test_token_redaction.py`, `test_ai_sanitization.py`,
  `test_main_window_sanitization.py`;
- реальные OAuth, публикации и API в рамках подготовки релиза не запускались.

## 5. Проверка готовности (Stage 6.10)

| Пункт | Результат |
| --- | --- |
| Зависимости и установка | `requirements.txt` и `pyproject.toml` согласованы; `pandas` удалён; entry points `run.py`, `python -m`, `threads-trend-hunter` |
| Конфигурация | `AppConfig`, `TTH_DATA_DIR`, создание каталогов и БД проверены тестами |
| Запуск без API-ключей | демо-режим и локальные fallback работают; секреты не требуются |
| Отсутствие интернета | демо-режим офлайн; реальные запросы имеют timeout и обрабатывают сетевые ошибки; live-проверка не выполнялась |
| Расположение данных | пути Linux/macOS/Windows и переопределение `TTH_DATA_DIR` документированы и проверены |
| Backup/restore | создание, список, safety-копия, restore и удаление `-wal`/`-shm` проверены тестом `tests/test_release_readiness.py` |
| Ошибка первого запуска | `app.py` перехватывает ошибку инициализации и показывает сообщение; `create_context()` создаёт каталоги/БД |
| Секреты в логах | существующие regression-тесты + санитизация Worker/AI/API/backup проходят |
| Сборка исполняемого приложения | **не настроена**; PyInstaller/spec/CI-сборки нет |

## 6. Резервное копирование и восстановление

- Копия создаётся SQLite backup API: вручную в **Settings → Данные и логи** или
  автоматически планировщиком раз в 24 часа (первая через 5 минут).
- Хранятся 30 последних копий.
- Восстановление из UI: выбрать копию → «Восстановить выбранную копию и закрыть
  приложение». Сервис создаёт safety-копию `before_restore`, вызывает
  `db.dispose()`, копирует файл; приложение нужно запустить заново.
- Ручное восстановление: закрыть приложение, заменить `trend_hunter.db`, удалить
  оставшиеся `trend_hunter.db-wal`/`-shm`, запустить приложение.
- Копии могут содержать личные данные — не публиковать и не коммитить.

## 7. Релизная комплектация

Должно входить в поставку:

- `threads_trend_hunter/` (весь пакет);
- `run.py`;
- `pyproject.toml`, `requirements.txt`, `README.md`, `LICENSE`;
- `docs/` (включая `screenshot.png`);
- опционально `tests/` для проверки.

Нельзя включать:

- `.git/`, `.venv/`, `venv/`, `__pycache__/`, `*.pyc`, `*.egg-info/`,
  `build/`, `dist/`;
- пользовательские `trend_hunter.db*`, `*.sqlite*`, `logs/`, `backups/`,
  `*.bak`, `*.dump`;
- `.env`, `*.secret`, `secrets.json`, ключи, токены, OAuth-файлы;
- legacy-артефакты в корне: `threads_knit_pipeline.py`, `threads_free_rank.py`,
  `threads_*.json`, `threads_*.txt`, `output_posts.txt` — приложение их не
  импортирует.

Готового механизма сборки исполняемого файла (PyInstaller, cx_Freeze, Nuitka,
briefcase, spec-файлов) в проекте нет. Добавлять новую систему упаковки в
рамках Stage 6.10 не планировалось; при необходимости это отдельная задача.

## 8. Шаги пользователя после установки

1. Запустить `python run.py` и проверить демо-сценарий офлайн.
2. Открыть **Settings → Данные и логи**, создать пробную резервную копию.
3. При необходимости подключить Threads: long-lived token или OAuth.
4. Отключить демо-режим, синхронизировать профиль/посты.
5. При необходимости настроить OpenAI-ключ или оставить локальные fallback.
6. Проверить очередь публикаций и оставить ручное подтверждение включённым,
   пока не завершена live-проверка.

## 9. Что препятствует production-релизу

1. **KI-003:** реальные Threads API/OAuth/публикация/OpenAI не проверены
   end-to-end на реальных ключах.
2. **KI-014:** нет миграций Alembic; обновление схемы на существующей БД может
   потребовать ручных действий (перед обновлением — backup).
3. **KI-015:** нет CI, линтера и type-check.
4. **KI-011/KI-001/KI-002:** нет проактивного учёта квот; публичные метрики
   официально недоступны; keyword search требует App Review.
5. Нет подписанного/собранного standalone-исполняемого файла.
6. Известная Windows-ошибка teardown временного `logs/app.log` в тестах
   (не влияет на функциональность приложения).
