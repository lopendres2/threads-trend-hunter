# ARCHITECTURE.md — фактическая архитектура

Документ описывает **то, что реально реализовано**, а не желаемую схему.
Дата среза: 2026-12-17.

## 1. Общая схема

```text
┌─────────────────────────────────────────────────────────────┐
│ PySide6 UI                                                  │
│ MainWindow → 7 pages → dialogs/widgets                      │
│ фоновые операции через Worker (QThreadPool)                 │
└───────────────────────────┬─────────────────────────────────┘
                            │ вызовы сервисов
┌───────────────────────────▼─────────────────────────────────┐
│ Services (бизнес-логика)                                    │
│ accounts, trends, scoring, ai, generation, publishing,      │
│ analytics, scheduler, backup, rate_limits, settings         │
└───────────────┬───────────────────────────────┬─────────────┘
                │                               │
┌───────────────▼───────────────┐   ┌───────────▼─────────────┐
│ Integrations                  │   │ Persistence             │
│ threads_api (official Meta)   │   │ db.py + models.py       │
│ oauth (localhost callback)    │   │ SQLite + SQLAlchemy     │
│ demo (synthetic data)         │   │ WAL, backup API         │
└───────────────────────────────┘   └─────────────────────────┘
```

Направление зависимостей: `ui → services → integrations/db`.
`context.py` — composition root, единственное место сборки сервисов.

## 2. Запуск приложения

`threads_trend_hunter/app.py`:

1. Создаёт `QApplication`, ставит Fusion, русскую локаль, QSS, иконку.
2. `create_context()`:
   - `AppConfig` (пути, `TTH_DATA_DIR`);
   - `setup_logging()` (ротация + буфер);
   - `Database` + `create_all()`;
   - `SettingsService`, `SecretStore`;
   - все сервисы;
   - `AppContext`.
3. `context.bootstrap_demo()`:
   - если `demo_mode=True`, создаёт демо-аккаунт и демо-посты;
   - если трендов нет — `trends.collect()`;
   - если анализа нет — `accounts.analyze_account(ai)`.
4. `MainWindow(context).show()`.
5. `context.scheduler.start()`.
6. `app.exec()`; при выходе `context.shutdown()` вызывает
   `scheduler.shutdown()` и `db.dispose()`.

Глобальный `sys.excepthook` логирует исключение и показывает `QMessageBox`.

Точки входа: `run.py`, `python -m threads_trend_hunter`,
консольный скрипт `threads-trend-hunter` (`app:main`).

## 3. Модули и ответственность

### 3.1 Корень пакета

| Файл | Ответственность |
| --- | --- |
| `app.py` | QApplication, тема, иконка, excepthook, запуск |
| `context.py` | `AppContext`, `create_context()`, `bootstrap_demo()`, `shutdown()` |
| `config.py` | пути, URL Meta, ключевые слова, `DEFAULT_SETTINGS`, `SecretStore` |
| `db.py` | engine, PRAGMA WAL/FK/synchronous, `session()`, `backup()`, `dispose()` |
| `models.py` | 9 таблиц, статусы, связи, свойства `is_demo`, `engagement_total` |
| `logging_setup.py` | `RotatingFileHandler` 2 МБ × 5 + буфер 400 строк |
| `utils.py` | naive UTC, парсинг дат, `local_str`, `format_count`, `ngram_overlap`, `clamp`, `log_scale` |

### 3.2 Integrations

| Файл | Ответственность |
| --- | --- |
| `threads_api.py` | клиент только документированных endpoints Meta; `ThreadsAPIError` с `permission_hint`; `PublishResult` |
| `oauth.py` | `LocalOAuthServer` на `127.0.0.1:8765/callback`, state, разбор callback |
| `demo.py` | `DEMO_PROFILE`, `demo_own_posts()`, 15 `demo_trend_items()`, `demo_publish()` |

Используемые endpoints:

- `GET /me` — профиль;
- `GET /{user-id}/threads` — свои посты;
- `GET /{media-id}/insights` — метрики своего поста;
- `GET /{user-id}/threads_insights` — метрики аккаунта;
- `GET /keyword_search` — публичный поиск;
- `POST /{user-id}/threads` — контейнер;
- `GET /{container-id}` — статус контейнера;
- `POST /{user-id}/threads_publish` — публикация;
- `GET /{media-id}` — permalink;
- `POST /oauth/access_token`, `GET /access_token`,
  `GET /refresh_access_token` — токены.

Методы `get_profile`, `publishing_limit`, `delete_post`, `debug_token`,
`parse_post_timestamp` реализованы, но в текущем UI/сервисах не вызываются.

### 3.3 Services

| Сервис | Ответственность |
| --- | --- |
| `accounts.py` | активный аккаунт, демо-аккаунт, подключение токеном, refresh, disconnect, sync профиля/постов, Insights, анализ аккаунта |
| `trends.py` | сбор (демо/API), upsert по `external_id`, дедуп, snapshots, пересчёт, AI-enrichment, запросы/фильтры, сохранение |
| `scoring.py` | классификация темы и формата, spam-фильтр, relevance, virality, trend_score, confidence |
| `ai.py` | OpenAI JSON-анализ, генерация 3 вариантов, n-граммная оригинальность, локальные fallback-и |
| `generation.py` | сохранение батча вариантов, статусы, редактирование, копия, счётчики, библиотека идей, управление идеями |
| `publishing.py` | планирование, публикация, ручное подтверждение, отмена, перенос, правка, очередь, календарь, stale recovery |
| `analytics.py` | dashboard, overview за N дней, агрегаты, темы, форматы, лучшее время, CSV-строки |
| `scheduler.py` | APScheduler jobs |
| `backup.py` | создание, список, prune, restore с safety-копией |
| `rate_limits.py` | окно rate-limit Threads API в `app_settings` |
| `settings.py` | кэш и типизированный доступ к `app_settings` |

### 3.4 UI

| Файл | Ответственность |
| --- | --- |
| `main_window.py` | сайдбар, `QStackedWidget`, 7 страниц, toast, навигация |
| `theme.py` | `APP_QSS` |
| `widgets.py` | `AppSignals`, `Worker` (QRunnable), `Badge`, `Card`, `StatCard`, `ScoreRing`, `BarList`, `MarkedCalendar`, `DemoBanner`, `EmptyState` |
| `dialogs.py` | `ScheduleDialog`, `EditTextDialog`, `confirm_publish`, `OAuthDialog` |
| `pages/dashboard.py` | статистика, фокус аккаунта, топ трендов, очередь, результаты |
| `pages/trends.py` | фильтры, сортировка, карточки, сохранение, генерация |
| `pages/generator.py` | 3 варианта, редактор, копирование, сохранение, отклонение, очередь, публикация |
| `pages/publishing.py` | календарь, таблица очереди/истории, approve/publish/edit/move/cancel |
| `pages/analytics.py` | сводка, темы, форматы, лучшее время, топ-посты, CSV, эффективность трендов |
| `pages/library.py` | библиотека идей: поиск, фильтры, редактирование, удаление, копирование, переход к тренду |
| `pages/settings.py` | 5 вкладок: аккаунт, AI, сбор, публикации, данные/логи |

## 4. Модель данных

SQLite, SQLAlchemy 2.x, `Base.metadata.create_all()`. Миграций (Alembic) нет.

| Таблица | Назначение | Ключевые поля/связи |
| --- | --- | --- |
| `app_settings` | настройки | `key` PK, `value` JSON, `updated_at` |
| `accounts` | аккаунты | `threads_user_id` unique, профиль, `is_active`, `token_expires_at` |
| `own_posts` | свои посты | unique (`account_id`, `external_id`), метрики, topic/format, `raw_json` |
| `trend_posts` | найденные посты | `external_id` unique, `source`, метрики, scores, `confidence`, `is_saved`, `is_hidden` |
| `trend_snapshots` | динамика метрик | FK `trend_post_id`, likes/replies/reposts/views, `captured_at` |
| `account_analyses` | история AI-анализа | topics/audience/tone/presentation/best_*/summary/style_prompt, `source` |
| `generated_posts` | варианты постов | FK trend/account, `variant_index`, `generation_key`, status, `originality_score` |
| `publications` | очередь/история | FK generated_post unique, status, `scheduled_at`, `published_at`, `external_*`, `requires_manual_approval`, `source`, `attempts`, `last_error` |
| `sync_runs` | журнал синхронизаций | `run_type`, timestamps, `status`, `fetched/inserted/updated`, `message` |

Связи:

- `Account` 1→N `OwnPost`, 1→N `AccountAnalysis`;
- `TrendPost` 1→N `TrendSnapshot`, 1→N `GeneratedPost`;
- `GeneratedPost` 1→1 `Publication` (unique FK, cascade delete);
- `Publication` и `GeneratedPost` ссылаются на `Account` с `SET NULL`.

Статусы:

- `GeneratedPost`: `draft`, `saved`, `selected`, `scheduled`,
  `awaiting_approval`, `publishing`, `published`, `failed`, `rejected`, `cancelled`.
- `Publication`: `scheduled`, `awaiting_approval`, `publishing`,
  `published`, `uncertain`, `failed`, `cancelled`.

Время везде хранится как naive UTC; локальное время — только на границе UI.

## 5. Потоки данных

### 5.1 Сбор трендов

```text
UI/Scheduler → TrendService.collect()
  demo_mode или нет токена?
    да  → demo_trend_items() (15 постов, source=demo)
    нет → ThreadsAPI.search_posts() по каждому keyword
  → _upsert(): dedup по external_id, snapshots при изменении метрик
  → _rescore_all(): score_post() для всех не скрытых
  → _enrich_with_ai(): топ-12, если AI настроен
  → settings.last_trend_sync, SyncRun
```

`_upsert` обновляет существующие посты, сохраняет `raw_json`, ставит
`has_metrics` и `metrics_source` (`demo`, `api` или `threads_keyword_search`).

### 5.2 Анализ аккаунта

```text
AccountService.analyze_account(ai)
  → sync_profile() (демо или API)
  → последние 40 OwnPost
  → AIService.analyze_account()
       configured? → OpenAI JSON
       иначе/ошибка → heuristic_account_analysis()
  → AccountAnalysis(source="ai"|"heuristic")
```

### 5.3 Генерация

```text
GenerationService.generate(trend_id, count=3)
  → последний AccountAnalysis
  → AIService.generate_variants()
       OpenAI → фильтр n-граммного пересечения >0.55
       недостаток/ошибка → heuristic_variants()
  → 3 GeneratedPost с общим generation_key, status="draft"
```

### 5.4 Планирование и публикация

```text
PublishingService.schedule(generated_post_id, scheduled_at)
  → validate_threads_text() ≤500 символов
  → одна Publication на GeneratedPost (или переиспользование)
  → source = "demo"|"threads_api" в момент планирования
  → status="scheduled", requires_manual_approval по настройке

process_due()
  → due scheduled
  → если manual ИЛИ auto_publish_enabled=False → awaiting_approval
  → если auto_publish_enabled=True → publish_publication() для остальных

publish_publication()
  → lock, status="publishing", attempts+=1
  → demo_mode ИЛИ source=="demo" → demo_publish()
  → иначе ThreadsAPI.publish_text():
       create container → wait status → threads_publish → permalink
  → status="published", OwnPost upsert
  → ошибка → status="failed", GeneratedPost="failed"
```

`recover_stale()` при старте переводит `publishing` старше 20 минут в
`failed`, чтобы не отправить пост повторно. Он **не** обновляет связанный
`GeneratedPost` (см. `KNOWN_ISSUES.md`).

### 5.5 Аналитика

`AnalyticsService.overview(days)` берёт `OwnPost` за период и предыдущий
период, считает сумму метрик, engagement (likes + 2×replies + 3×reposts +
2×quotes), engagement rate (от views), группирует по topic/format, ищет
лучшее локальное время (weekday/hour) и топ-10 постов. Dashboard дополнительно
показывает тренды, идеи, очередь и последние публикации.

## 6. Потоки и конкурентность

- UI-операции, которые могут блокировать, выполняются через `Worker`
  (`QRunnable` + `QThreadPool`); результат/ошибка приходят через Qt signals.
- APScheduler `BackgroundScheduler` работает в отдельных потоках.
- `PublishingService._lock` (`threading.Lock`) защищает от одновременной
  отправки одной публикации из UI и планировщика.
- SQLAlchemy sessions короткоживущие, `expire_on_commit=False`,
  `check_same_thread=False`; SQLite в WAL.
- `SchedulerService` использует `max_instances=1`, `coalesce=True`,
  `misfire_grace_time=300`.

## 7. Планировщик

| Job | Интервал | Условия |
| --- | --- | --- |
| `publishing_queue` | 30 секунд | всегда; `process_due()` |
| `trend_collection` | `parser_interval_minutes` (мин. 10, по умолчанию 60) | `parser_enabled`; в real-режиме нужен токен |
| `account_sync` | 3 часа | real-режим + токен |
| `token_refresh` | 24 часа | real-режим + токен |
| `daily_backup` | 24 часа, первый через 5 минут | всегда |

При старте вызывается `recover_stale()`.

## 8. Настройки и секреты

`DEFAULT_SETTINGS` (SQLite `app_settings`): `demo_mode=True`,
`require_manual_approval=True`, `auto_publish_enabled=False`,
`parser_enabled=True`, `parser_interval_minutes=60`,
`collect_period_days=7`, `collect_search_type=TOP`, `collect_limit=50`,
`keywords`, `niche_keywords`, `openai_model=gpt-4o-mini`,
`openai_base_url`, `style_notes`, `allow_demo_publish=True`.

`SecretStore`:

- приоритет — память/keyring (сохранённый для подключённого аккаунта секрет):
  `THREADS_ACCESS_TOKEN`, `OPENAI_API_KEY`/`LLM_API_KEY`, `THREADS_APP_ID`;
- затем env как fallback: `THREADS_ACCESS_TOKEN`, `OPENAI_API_KEY`/`LLM_API_KEY`,
  `THREADS_APP_ID`, `THREADS_APP_SECRET`;
- при недоступном keyring — память до закрытия приложения + явное
  предупреждение/исключение `SecretStoreError`;
- App Secret используется только для обмена кода на токен и не сохраняется.

## 9. Ошибки, логи, бэкапы

- `ThreadsAPIError` содержит status/error code/payload, число попыток,
  `retry_after`, разобранные заголовки лимитов и `permission_hint`
  (права, rate limit, токен, временная недоступность).
- GET/HEAD повторяются с bounded exponential backoff при 429/5xx и сетевых
  ошибках; постоянные 4xx не повторяются. POST с побочными эффектами не
  повторяется вслепую: неопределённый результат — `ThreadsAPIUncertainError`.
- `describe_api_error()` — единая безопасная формулировка для UI; сервисы
  пишут её в `last_error`/`SyncRun`, `Worker` не показывает traceback.
- 429 сохраняется в `app_settings`, и планировщик пропускает реальные вызовы
  до конца окна (без миграции схемы).
- Сервисы логируют ошибки и пробрасывают их в UI; `Worker` показывает toast.
- Лог: `logs/app.log`, 2 МБ × 5, плюс буфер 400 строк для Settings.
- Бэкап: SQLite native backup API; файлы
  `backups/trend_hunter_<label>_<timestamp>.db`; хранится 30 последних.
- Restore: safety-копия `before_restore`, `db.dispose()`, копирование файла;
  sidecar-файлы `-wal`/`-shm` не остаются; требуется перезапуск приложения.

## 10. Точки расширения

- Новая соцсеть: реализовать провайдер сбора/публикации и использовать
  существующее поле `source` в `TrendPost`/`Publication`.
- Новый источник метрик: заполнять `likes/replies/reposts/quotes/views` и
  `metrics_source`; scoring уже учитывает наличие метрик.
- Новый AI-провайдер: OpenAI-совместимый `base_url` уже поддерживается; можно
  добавить свою реализацию `AIService`.
- Новые типы публикаций (изображения/видео): сейчас **не реализованы**;
  потребуется расширить `ThreadsAPI`, `Publication` и UI.
- Миграции: сейчас `create_all()`; для эволюции схемы нужен Alembic.

## 11. Фактические ограничения архитектуры

- Один процесс, один пользователь; нет API-сервера и multi-tenant.
- Нет слоя миграций и версионирования схемы.
- Нет DI-контейнера: зависимости передаются вручную из `context.py`.
- Нет rate-limiter/quota tracker для 2 200 keyword-запросов и 250 публикаций.
- Нет image/video/carousel publishing.
- Нет Profile Discovery / `profile_posts`.
- Нет CI, линтера и type-check.
