# AGENTS.md — инструкции для будущих сессий OpenCode

Этот файл — точка входа в проект. Он описывает, как безопасно продолжать работу,
не перечитывая всю историю переписки и не ломая уже проверенные части системы.

## 1. Обязательный порядок чтения

1. Прочитай `AGENTS.md` (этот файл) и `docs/STATUS.md`.
2. Затем прочитай только те разделы документации, которые относятся к текущей
   задаче: `docs/PROJECT.md`, `docs/ARCHITECTURE.md`, `docs/ROADMAP.md`,
   `docs/DECISIONS.md`, `docs/KNOWN_ISSUES.md`.
3. Не перечитывай весь проект без необходимости. Используй `grep`, `glob` и
   точечное чтение файлов.
4. Перед изменением кода изучи существующую реализацию и тесты.
5. После выполнения задачи обнови `docs/STATUS.md`. Если изменилась
   архитектура — `docs/ARCHITECTURE.md`. Если принято решение — `docs/DECISIONS.md`.
   Выполненные пункты отметь в `docs/ROADMAP.md`. Новые проблемы зафиксируй в
   `docs/KNOWN_ISSUES.md`.
6. Не отмечай функцию выполненной без проверки. Разделяй «код написан»,
   «проверено в демо-режиме» и «проверено на реальном API/ключах».

## 2. Двенадцать правил дальнейшей работы

Это правила, заданные владельцем проекта. Соблюдай их буквально.

1. Перед началом работы прочитай `AGENTS.md` и `STATUS.md`.
2. Затем прочитай только те разделы документации, которые относятся к текущей задаче.
3. Не перечитывай весь проект без необходимости.
4. Не создавай повторно уже реализованные модули.
5. Перед изменением кода изучай существующую реализацию.
6. Сохраняй совместимость с текущей архитектурой.
7. После выполнения задачи обновляй `STATUS.md`.
8. Если изменена архитектура, обновляй `ARCHITECTURE.md`.
9. Если принято новое техническое решение, фиксируй его в `DECISIONS.md`.
10. Отмечай выполненные пункты в `ROADMAP.md`.
11. Не отмечай функцию выполненной без проверки.
12. При обнаружении проблем фиксируй их в `KNOWN_ISSUES.md`.

## 3. Границы проекта

- Это локальное однопользовательское desktop-приложение на Python + PySide6.
- Источник данных — **только официальный Threads API Meta**. Запрещены
  HTML-скрапинг, обход CAPTCHA, обход авторизации, неофициальные endpoints и
  поддельные аккаунты.
- Нельзя выдумывать метрики. Официальный публичный `keyword_search` не отдаёт
  likes/replies/reposts; такие посты обязаны иметь `has_metrics=False`,
  `confidence="low"` и честную пометку в UI.
- Секреты хранятся в OS keyring или переменных окружения. Не записывай токены,
  App Secret и API-ключи в SQLite, `.env`, README, логи или git.
- Публикация по умолчанию требует ручного подтверждения. Глобальная
  автопубликация — дополнительный предохранитель, а не замена ручному флагу.
- Демо-режим и демо-публикации должны быть явно помечены и никогда не должны
  выглядеть как реальная отправка в Threads.
- Не удаляй и не переписывай работающие функции без явной необходимости.
- Не начинай следующий этап разработки без отдельного разрешения владельца.

## 4. Стек и команды

- Python `>=3.11` (в текущем окружении проверено на 3.11.2).
- PySide6, SQLAlchemy 2.x, SQLite (WAL), APScheduler 3.x, OpenAI SDK,
  keyring, requests.
- `pandas` удалён из зависимостей в Stage 6.10 как неиспользуемый. Не добавляй
  его обратно без необходимости.

Запуск:

```bash
cd '/home/anton/Documents/Default Project'
python3 run.py
# или
python3 -m threads_trend_hunter
```

Тесты и проверки:

```bash
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v   # 350+ тестов
python3 -m compileall -q threads_trend_hunter tests run.py
QT_QPA_PLATFORM=offscreen python3 -m unittest tests.test_ui_smoke -v
```

Headless-запуск (ожидаемый код выхода 124 — это таймаут, а не ошибка):

```bash
QT_QPA_PLATFORM=offscreen timeout 5 python3 -m threads_trend_hunter
```

Данные по умолчанию: `~/.local/share/threads-trend-hunter/` (Linux),
`TTH_DATA_DIR` переопределяет каталог. Внутри: `trend_hunter.db`, `logs/`,
`backups/`.

## 5. Карта проекта

```text
threads_trend_hunter/
  app.py                 # QApplication, тема, глобальный excepthook
  context.py             # composition root, bootstrap_demo(), shutdown()
  config.py              # пути, константы, DEFAULT_SETTINGS, SecretStore
  db.py                  # SQLAlchemy engine, WAL, session(), backup()
  models.py              # 9 таблиц, статусы, связи
  logging_setup.py       # RotatingFileHandler + буфер для UI
  utils.py               # UTC, парсинг дат, n-граммы, форматирование

  integrations/
    threads_api.py       # только документированные endpoints Meta
    oauth.py             # localhost callback :8765/callback + state
    demo.py              # 15 синтетических трендов, демо-профиль, симулятор

  services/
    accounts.py          # подключение, профиль, свои посты, Insights, анализ
    trends.py            # сбор, upsert, дедупликация, пересчёт, AI-enrichment
    scoring.py           # темы, форматы, relevance/virality/trend_score
    ai.py                # OpenAI JSON + локальные fallback-и
    generation.py        # 3 варианта, статусы, библиотека идей, управление
    publishing.py        # очередь, ручное подтверждение, отправка, uncertain
    analytics.py         # dashboard, overview, темы, форматы, эффективность
    scheduler.py         # APScheduler: очередь, сбор, sync, токен, бэкап
    backup.py            # SQLite backup API, restore, prune
    rate_limits.py       # окно rate-limit Threads API в app_settings
    settings.py          # типизированный доступ к app_settings

  ui/
    main_window.py       # сайдбар и 7 страниц
    theme.py             # QSS
    widgets.py           # Worker, Badge, Card, календарь, графики
    dialogs.py           # расписание, редактирование, подтверждение, OAuth
    pages/               # dashboard, trends, generator, library, publishing,
                         # analytics, settings
tests/                   # 350+ unittest-тестов, включая headless UI smoke
docs/                    # проектная документация, RELEASE.md и скриншот
```

Слои: `ui → services → integrations/db`. Не добавляй обращения UI напрямую к
SQLAlchemy-моделям или HTTP-клиенту в обход сервисов.

## 6. Что считается проверкой

- Юнит/сервисные тесты: `python3 -m unittest discover -s tests -v`.
- Компиляция: `python3 -m compileall -q threads_trend_hunter tests run.py`.
- UI: headless smoke + запуск приложения на 5 секунд.
- Реальный Threads API, OAuth, публикация и OpenAI **не считаются
  проверенными**, пока нет реальных ключей и подтверждённого ответа API.
  В текущем окружении переменные `THREADS_ACCESS_TOKEN`, `OPENAI_API_KEY`,
  `LLM_API_KEY`, `THREADS_APP_ID`, `THREADS_APP_SECRET` не заданы.
- Проект является git-репозиторием (ветка `main`, origin —
  `https://github.com/lopendres2/threads-trend-hunter.git`). CI по-прежнему нет.
  Не ссылайся на CI или коммиты, которых нет в истории.

## 7. Известные ограничения (кратко)

Полный список — в `docs/KNOWN_ISSUES.md`. Самое важное:

- публичные метрики Threads официально недоступны;
- реальные API/OAuth/AI-пути не проверены end-to-end (KI-003);
- нет миграций, линтера, type-check и CI;
- нет готовой standalone-сборки исполняемого приложения;
- `Publication.source`, `disconnect()` и `recover_stale()` исправлены и покрыты
  тестами (см. `KNOWN_ISSUES.md`); остаются ограничения multi-account и квот;
- часть импортов и методов API не задействована (KI-016).

## 8. Текущий следующий шаг

Stage 6.10 (подготовка релиза) завершён. Следующий логичный этап —
**проверка на реальных ключах и production-hardening**, а не добавление новых
функций. Чек-лист и порядок — в `docs/ROADMAP.md` (этап 10), инструкции по
установке и поставке — в `README.md` и `docs/RELEASE.md`. Начинать этап 10 можно
только с явного разрешения владельца.
