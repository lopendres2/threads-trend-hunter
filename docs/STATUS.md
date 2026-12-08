# STATUS.md — текущее состояние

Дата среза: **2026-12-08**. Проект: `/home/anton/Documents/Default Project`.
Проект инициализирован как git-репозиторий (ветка `main`, HEAD
`3fadeb2 stabilization-wave-1`); CI по-прежнему нет.

## 1. Краткий вывод

- Все основные модули из технического задания реализованы.
- Демо-сценарий «тренд → 3 варианта → публикация → аналитика» работает и
  покрыт тестами.
- Приложение запускается, 6 страниц рендерятся, планировщик стартует.
- Реальные Threads API, OAuth, публикация и OpenAI **не проверены**:
  в окружении нет ключей.
- Публичные likes/replies/reposts официально недоступны; приложение честно
  работает без них.
- Следующий этап — проверка на реальных ключах и hardening, не новые функции.

## 2. Окружение

| Компонент | Факт |
| --- | --- |
| ОС | Linux |
| Python | 3.11.2 (проект требует `>=3.11`) |
| PySide6 | 6.12.1 (Essentials + shiboken6), установлен для пользователя |
| SQLAlchemy | 2.1.9 |
| APScheduler | 3.11.3 |
| openai | 3.59.0 |
| keyring | 25.7.0 |
| requests | 2.34.2 |
| pandas | 3.1.2 установлен, но **не импортируется** в коде |
| `.venv` | существует, но размер ~32K, python — symlink на системный 3.11, PySide6 внутри нет; для запуска не используется |
| Секреты | `THREADS_ACCESS_TOKEN`, `OPENAI_API_KEY`, `LLM_API_KEY`, `THREADS_APP_ID`, `THREADS_APP_SECRET` — **не заданы** |

## 3. Проверки, которые реально выполнялись

### 3.1 Тесты

```bash
cd '/home/anton/Documents/Default Project'
python3 -m unittest discover -s tests -v
```

Результат после волны 1: **Ran 38 tests in 11.087s — OK**.

Состав:

- `tests/test_utils.py` — 5 тестов (даты, форматирование, n-граммы, UTC);
- `tests/test_scoring.py` — 6 тестов (темы, релевантность, спам, метрики);
- `tests/test_services.py` — 11 тестов (демо-сид, дедуп, фильтры, генерация,
  ручное подтверждение, автопубликация, редактирование, запрет правки после
  публикации, бэкап, fallback-анализ);
- `tests/test_stabilization.py` — 8 тестов волны 1: `recover_stale`,
  `disconnect`/`active_account`, предупреждение keyring, demo/real guard,
  `reschedule`;
- `tests/test_threads_api.py` — 2 теста aware UTC для `since`/`until`;
- `tests/test_oauth.py` — 5 тестов обязательной проверки OAuth `state`;
- `tests/test_ui_smoke.py` — 1 тест (headless-рендер всех 6 страниц).

### 3.2 Компиляция

```bash
python3 -m compileall -q threads_trend_hunter tests run.py
```

Результат: без ошибок.

### 3.3 Headless UI

```bash
QT_QPA_PLATFORM=offscreen python3 -m unittest tests.test_ui_smoke -v
```

Результат: тест проходит, все страницы навигации открываются.

### 3.4 Запуск приложения

```bash
QT_QPA_PLATFORM=offscreen timeout 5 python3 -m threads_trend_hunter
```

Результат: приложение стартует, планировщик запускается, автосбор демо-трендов
отрабатывает (`получено 15, новых 0` на уже заполненной базе), код выхода
`124` — ожидаемый таймаут. Проверочный запуск использовал каталог по умолчанию
`~/.local/share/threads-trend-hunter`.

### 3.5 Ручные probe-проверки (не входят в набор тестов)

- Клиент `ThreadsAPI` с fake HTTP session: проверено формирование запросов
  `keyword_search`, `threads` (container), `threads_publish`, чтения
  permalink, а также URL авторизации.
- `disconnect()` на «real-only» установке: после отключения `demo_mode=True`,
  но `active_account()` возвращает неактивный реальный аккаунт (подтверждено).
- Backup/restore: после restore остаётся только `trend_hunter.db`, sidecar
  `-wal`/`-shm` не остаются; safety-копия создаётся.
- Внешняя документация Meta: keyword search требует App Review, лимит
  2 200 запросов/24 ч, публичные метрики не отдаются.

## 4. Что работает (проверено)

- Запуск desktop-приложения и навигация по 6 разделам.
- Демо-режим по умолчанию: демо-аккаунт, демо-посты, 15 демо-трендов.
- Сбор демо-трендов, дедупликация по `external_id`, повторный сбор не плодит
  дубликаты.
- Фильтры 24 ч / 7 дней / 30 дней, темы, сортировки, сохранение.
- Детерминированный scoring, включая low-confidence режим без метрик.
- Генерация 3 разных вариантов через локальный fallback; ограничение 500
  символов; редактирование; сохранение/отклонение.
- Планирование, ручное подтверждение, автопубликация с двумя предохранителями,
  редактирование (проверено тестами).
- S1: `recover_stale()` переводит в `failed` и публикацию, и связанный
  `GeneratedPost` (проверено тестом).
- S2: `disconnect()` создаёт/активирует демо-аккаунт; `active_account()` больше
  не возвращает неактивный реальный аккаунт (проверено тестами).
- S3: ошибка keyring при подключении токена сохраняется в
  `AccountService.last_secret_warning` и показывается в Settings/OAuth
  (проверено тестами сервиса и UI smoke).
- S4: публикация при несовпадении сохранённого `source` и текущего demo/real
  режима блокируется; `reschedule()` обновляет `source`; UI предупреждает о
  смене режима при непустой очереди (проверено тестами).
- S5: `since`/`until` в Threads API считаются как UTC независимо от локальной
  TZ (проверено тестами с fake HTTP session).
- S6: OAuth callback без точного `state` отклоняется в browser и manual flow
  (проверено unit-тестами).
- Демо-публикация и запись в историю публикаций (проверено тестом).
- Аналитика на демо-данных: overview, темы, форматы, топ-посты (проверено).
- Бэкап SQLite (тест) и restore с safety-копией (ручной probe).
- Логи с ротацией, ключи в keyring/env, отсутствие секретов в SQLite.
- Headless UI smoke и компиляция.

## 5. Что реализовано, но не проверено на реальных данных

- `GET /me`, профиль, свои посты, media/user Insights.
- `GET /keyword_search` с реальным `threads_keyword_search`.
- OAuth: authorize → callback → обмен кода → long-lived token.
- Refresh long-lived token и обработка истечения.
- Реальная публикация текста через `threads` + `threads_publish`.
- OpenAI-анализ аккаунта, AI-enrichment трендов, AI-генерация и JSON mode.
- Планировщик в real-режиме (сбор, sync, refresh, бэкап).
- Обработка реальных ошибок Meta (права, rate limit, истёкший токен) в UI.
- Отмена и перенос публикации, запись `OwnPost` после публикации: код
  реализован; перенос проверен тестом на обновление `source`, отмена и запись
  `OwnPost` — без отдельных тестов.
- OAuth browser/manual flow: обязательный `state` проверен unit-тестами,
  реальный callback Meta не проверен.

## 6. Что не работает / не реализовано

- Публичные likes/replies/reposts из официального поиска получить нельзя.
  Это ограничение Meta, а не баг; приложение не подставляет цифры.
- Нет публикации изображений/видео/карусели — только текст.
- Нет Profile Discovery / `profile_posts`.
- Нет миграций Alembic; схема создаётся `create_all()`.
- Нет линтера, type-check, CI.
- Нет git-репозитория.
- Нет учёта квоты 2 200 keyword-запросов и 250 публикаций на уровне приложения.
- Нет точного планирования refresh по `expires_at` (refresh раз в 24 часа).
- `pandas` объявлен, но не используется; есть неиспользуемые импорты и методы
  API (`get_profile`, `publishing_limit`, `delete_post`, `debug_token`,
  `parse_post_timestamp`).
- Настройки `timezone`, `niche_keywords`, `onboarding_done` сохраняются, но
  не влияют на поведение; UI-подсказка «не более 20 запросов за цикл» не
  enforced.

Подробности и приоритеты — в `docs/KNOWN_ISSUES.md`.

## 7. Что осталось сделать (по порядку)

1. **Волна 1 (S1–S6) выполнена:** KI-006, KI-005, KI-028, KI-004, KI-029,
   KI-009 исправлены и проверены тестами.
2. **Следующий шаг — KI-003 / этап 10:** реальные ключи и end-to-end проверка
   (см. `ROADMAP.md`). Только с отдельным разрешением владельца.
3. После real-проверки — волна P2: KI-007, KI-008, KI-030, KI-010,
   KI-011/032, KI-027, KI-018, KI-012/013, KI-022, KI-025/026, KI-021.
4. Добавить миграции, линтер/type-check, CI, git-историю.
5. Актуализировать или удалить непригодный `.venv`.
6. После каждой волны — обновлять `STATUS.md`, `ROADMAP.md`, `KNOWN_ISSUES.md`.

## 8. Созданная документация

- `AGENTS.md` — правила и карта проекта для будущих сессий.
- `docs/PROJECT.md` — требования и критерии приёмки.
- `docs/ARCHITECTURE.md` — фактическая архитектура, данные, потоки.
- `docs/ROADMAP.md` — этапы и следующий шаг.
- `docs/STATUS.md` — этот файл.
- `docs/DECISIONS.md` — принятые технические решения.
- `docs/KNOWN_ISSUES.md` — подтверждённые проблемы и ограничения.

## 9. Ограничение текущего этапа

Следующий этап разработки **не начат**. Для его начала требуется отдельное
разрешение владельца проекта.

## 10. Аудит стабилизации (2026-12-07)

Проведён аудит всех 33 записей `docs/KNOWN_ISSUES.md`. Исходный код не
изменялся, реальные аккаунты не подключались, публикации не выполнялись,
схема БД не менялась.

Фактическая критичность для этапа стабилизации:

- **P1 (высокая):** KI-003, KI-004, KI-005, KI-006, KI-028.
- **P2 (средняя):** KI-001, KI-002, KI-007, KI-008, KI-009, KI-010, KI-011,
  KI-014, KI-018, KI-019, KI-020, KI-022, KI-025, KI-027, KI-029, KI-030,
  KI-031, KI-032.
- **P3 (низкая/гигиена):** KI-012, KI-013, KI-015, KI-016, KI-017, KI-021,
  KI-023, KI-026, KI-033.
- **INFO:** KI-024.

Критических P0 не выявлено: ни один подтверждённый дефект не приводит к
необратимой реальной публикации без действия пользователя. Наибольший риск
для доверия к приложению — несогласованность режима demo/real (KI-004),
потеря токена без предупреждения (KI-028) и рассинхронизация статусов
(KI-006).

Приоритетные задачи первого этапа: KI-006, KI-005, KI-028, KI-004, затем
KI-029, KI-009, KI-007, KI-008, KI-030. В `ROADMAP.md` этап 10 ссылается на
старые ID (KI-003/004/005); фактические ID — KI-004/005/006.

На момент аудита было 23 теста; после волны 1 — 38 (см. раздел 11).

Следующий этап не начат; требуется разрешение владельца.

## 11. Волна 1 стабилизации (2026-12-07)

Выполнены S1–S6. Схема БД не менялась, Alembic не добавлялся, реальные
аккаунты не подключались, публикации не выполнялись.

| Задача | Проблема | Что изменено | Проверка |
|---|---|---|---|
| S1 | KI-006 | `recover_stale()` обновляет `GeneratedPost.status="failed"` | `test_stabilization.py` |
| S2 | KI-005 | `disconnect()` создаёт/активирует демо-аккаунт; `active_account()` не возвращает неактивный real | `test_stabilization.py` |
| S3 | KI-028 | Ошибка keyring сохраняется в `last_secret_warning` и показывается в Settings/OAuth | `test_stabilization.py`, UI smoke |
| S4 | KI-004 | Публикация блокируется при смене demo/real; `reschedule()` обновляет `source`; UI предупреждает о непустой очереди | `test_stabilization.py` |
| S5 | KI-029 | `since`/`until` переводятся в UTC перед `.timestamp()` | `test_threads_api.py` |
| S6 | KI-009 | OAuth callback требует точный непустой `state` в browser и manual flow | `test_oauth.py` |

Итоговые проверки:

- `python3 -m unittest discover -s tests` — **38 тестов, OK**;
- `python3 -m compileall -q threads_trend_hunter tests run.py` — без ошибок;
- `QT_QPA_PLATFORM=offscreen python3 -m unittest tests.test_ui_smoke -v` — OK;
- `QT_QPA_PLATFORM=offscreen timeout 5 python3 -m threads_trend_hunter` —
  приложение стартует, планировщик запускается, код `124` — ожидаемый таймаут.

На момент волны 1 git ещё не был инициализирован; затем репозиторий создан
(ветка `main`, HEAD `3fadeb2 stabilization-wave-1`). `ROADMAP.md` в этой
волне не обновлялся и содержит старые ID этапа 10.

## 12. Trend Intelligence Stage 0 + Stage 1 (2026-12-08)

Выполнены только baseline и унификация формул вовлечения. Формулы
`virality_score` и `trend_score`, веса, пороги и алгоритм ранжирования **не
менялись**; snapshot velocity не внедрялась; схема БД, UI, публикации,
календарь и генерация не затрагивались.

### 12.1. Stage 0 — baseline

- `tests/fixtures/demo_scores_baseline.json` — 15 demo-постов, фиксированное
  время `2026-12-07T12:00:00`, поля `topic`, `relevance`, `virality`,
  `trend_score`, `confidence`, `reasons`.
- `tests/test_scoring_baseline.py` — сравнивает текущий расчёт с fixture.
- После Stage 1 все 15 постов совпали по `trend_score`, `virality_score`,
  `relevance_score`, теме и `confidence` (0 изменений).

### 12.2. Stage 1 — единые метрики

| Файл | Изменение |
|---|---|
| `services/scoring.py` | `ENGAGEMENT_WEIGHTS`, `VIEWS_WEIGHT`, `engagement_actions()`, `weighted_engagement()`; `_weighted_engagement()` оставлен alias-ом; `describe_metrics()` учитывает quotes и отдаёт `engagement_actions` |
| `services/analytics.py` | `engagement_of()` — alias над общей формулой; `_rate_block()` считает ER только по постам с `views > 0`, добавлены `views_coverage`, `engagement_rate_raw`, `engagement_rate_capped`; `_aggregate()`/`_group()` используют общую формулу; ER ограничен 100% на отображении |
| `services/trends.py` | `metrics_changed` учитывает `quotes`; сортировка `sort="engagement"` использует `ENGAGEMENT_WEIGHTS` (включая quotes) |
| `models.py` | `TrendPost.engagement_total` = взвешенные действия без просмотров |

### 12.3. Проверки

- `python3 -m unittest discover -s tests -v` — **48 тестов, OK**;
- `python3 -m compileall -q threads_trend_hunter tests run.py` — OK;
- `QT_QPA_PLATFORM=offscreen python3 -m unittest tests.test_ui_smoke -v` — OK;
- baseline-сравнение 15 demo-постов — расхождений нет;
- коммит не создавался.

### 12.4. Ограничения Stage 1

- `TrendSnapshot` не хранит `quotes`: изменение только quotes создаёт
  снапшот, но будущая дельта по quotes в нём не отражается.
- UI аналитики показывает уже ограниченный ER (≤100%), но пока не выводит
  `engagement_rate_raw`, `engagement_rate_capped` и `views_coverage`.
- `TrendPost.engagement_total` лениво импортирует `scoring`, чтобы не
  дублировать веса; это осознанный компромисс ради единого источника истины.
- При smoke-запуске приложения планировщик выполнил автосбор в пользовательском
  demo-каталоге: у всех 15 demo-трендов обновились `last_seen_at`, `published_at`
  и `raw_json.timestamp`, изменился `last_trend_sync`, добавлена запись
  `SyncRun` id=4. Метрики, оценки, темы, `confidence`, публикации, генерация и
  схема БД не менялись. Причина сдвига `published_at`: `demo_trend_items()`
  заново строит timestamp относительно `now`, а `_upsert()` перезаписывает
  `published_at` при каждом сборе (см. KI-034).
- Реальные Threads API/OAuth/OpenAI по-прежнему не проверены (нет ключей).

## 13. Trend Intelligence Stage 2 — приоритет topic_tag (2026-12-08)

Изменено только определение тематики: известный `topic_tag` поста теперь
имеет приоритет над эвристикой по тексту. Формулы `virality_score`,
`trend_score`, `engagement_actions`/`weighted_engagement`, веса и пороги не
менялись; аналитика, генерация, схема БД и пользовательские настройки не
затрагивались.

### 13.1. Поведение

- `classify_topic(text, topic_tag)`: если `topic_tag` после нормализации
  (lowercase, схлопывание пробелов) входит в `TOPIC_LABELS`, возвращается он.
- Пустой, отсутствующий или неизвестный тег обрабатывается прежней
  эвристикой по `text + topic_tag`; совместимость с постами без тега
  сохранена.
- `score_post()` использует обновлённый `classify_topic()`, поэтому в
  `relevance_score()` может измениться бонус `+5` за тему из `MAIN_TOPICS`.
  Это единственное ожидаемое изменение оценок: `relevance` на ±5,
  `trend_score` на ±2.1; `virality`, `confidence` и `reasons` не меняются.

### 13.2. Тесты

- `tests/test_scoring.py`: приоритет известного тега, нормализация,
  неизвестный/пустой/отсутствующий тег, сохранение non-topic оценок.
- `tests/test_scoring_baseline.py`: baseline fixture оставлен без изменений;
  text-only расчёт по-прежнему совпадает с Stage 0, отдельный тест проверяет,
  что приоритет тега меняет только topic-зависимые оценки.

### 13.3. Проверки

- `python3 -m unittest discover -s tests -v` — **55 тестов, OK**;
- `python3 -m compileall -q threads_trend_hunter tests run.py` — OK;
- коммит не создавался; пользовательская БД и приложение не запускались.

### 13.4. Риски

- У 10 из 15 demo-постов `topic_tag` расходится с эвристикой. После Stage 2
  их тема берётся из тега, поэтому у 8 постов `relevance` снижается на 5,
  а `trend_score` — на 2.1. Это следствие приоритета тега, а не изменение
  формул.
- Существующие записи в БД не переклассифицируются: `_upsert()` обновляет
  `topic` только у новых постов (см. KI-035).
- `analytics._group()` по-прежнему классифицирует `OwnPost` по тексту без
  `topic_tag`; аналитика в этой задаче не менялась.

## 14. Trend Intelligence Stage 3 — скорость по снимкам (2026-12-08)

Добавлен standalone-расчёт скорости роста вовлечённости по двум последним
`TrendSnapshot`. Итоговые формулы `virality_score` и `trend_score` не
менялись; интеграция в них оставлена для Stage 4.

### 14.1. Поведение

- `engagement_velocity()` сортирует снимки по `captured_at`, берёт два
  последних и считает разницу `weighted_engagement` (включая views).
- Даты нормализуются в naive UTC; timezone-aware и naive значения дают
  одинаковый результат, а невалидные timestamps снимков игнорируются.
- Разница делится на интервал в часах и умножается на `recency_decay()`:
  `0.5 ** (age / 24)`, где `age` — возраст последнего снимка в часах.
- Отрицательный рост метрик ограничивается нулём.
- Fallback на `lifetime_velocity()` (прежняя `weighted / age`):
  меньше двух снимков, интервал `< 15 минут`, последний снимок старше
  `48 часов`, будущий или некорректный timestamp.
- Отсутствие истории возвращает lifetime velocity, а не ноль.
- `lifetime_velocity()` вынесена как общая функция; `virality_score()`
  использует её для прежнего расчёта без изменения результата.
- `TrendService.snapshot_velocity(trend, now=...)` передаёт снимки и текущие
  метрики `TrendPost` в общий расчёт.

### 14.2. Ограничения Stage 3

- `TrendSnapshot` не хранит `quotes`, поэтому в снапшотной дельте quotes
  учитываются как 0. Это ограничение схемы, не менявшейся с Stage 1.
- Новая скорость пока не влияет на `virality_score`/`trend_score` — это
  Stage 4.
- Полураспад recency decay выбран равным 24 часам; константа
  `SNAPSHOT_RECENCY_HALF_LIFE_HOURS` вынесена для настройки.
- Снимки создаются только при изменении метрик, поэтому у поста с
  неизменными метриками истории может не быть.

### 14.3. Проверки

- `python3 -m unittest discover -s tests -v` — **76 тестов, OK**;
- `python3 -m compileall -q threads_trend_hunter tests run.py` — OK;
- коммит не создавался; пользовательская БД и приложение не запускались.

## 15. Trend Intelligence Stage 4 — snapshot velocity в virality (2026-12-08)

`virality_score()` переведён на explainable-формулу из четырёх компонентов.
Snapshot velocity из Stage 3 используется, если история снимков достаточна;
иначе сохраняется fallback на lifetime velocity. `trend_score` не менялся.

### 15.1. Формула и параметры

```text
virality = 100 * (0.35*scale + 0.30*velocity + 0.10*freshness + 0.25*er)
```

- `scale = log_scale(weighted_engagement, 50000)`, ограничен `0..1`;
- `velocity = log_scale(engagement_velocity, 2000)`, ограничен `0..1`;
- `freshness = exp(-age_hours / 72)`, ограничен `0..1`;
- `er = engagement_actions / views`, только при конечном `views >= 50`
  (NaN/inf/нечисловые → ER отсутствует);
- `er_component = er / 0.20`, ограничен `0..1`;
- при отсутствии ER (`views < 50`, NaN/inf/нечисловые) компонент исключается,
  а веса
  `0.35/0.30/0.10` нормализуются к сумме `1.0`;
- результат ограничен `0..100`; NaN/inf нейтрализуются;
- `engagement_velocity()` — Stage 3: два последних снимка, дельта
  weighted engagement, интервал, recency decay `0.5 ** (age / 24)`;
- fallback на `lifetime_velocity()`: меньше двух снимков, интервал
  `< 15 минут`, последний снимок старше `48 часов`, будущий/невалидный
  timestamp;
- посты без метрик сохраняют прежний low-confidence режим
  `rank_signal + freshness` и не получают выдуманных компонентов.

Нормализация через `log_scale` выбрана как продолжение прежней формулы
(она уже использовала `log_scale` для scale и velocity). Параметры вынесены
в константы `SCALE_CEIL`, `VEL_CEIL`, `ER_TARGET`,
`FRESHNESS_TAU_HOURS`, `ER_MIN_VIEWS`, `VIRALITY_WEIGHTS`.

### 15.2. Объяснимость

- `ScoreResult.components` содержит `mode`, `scale`, `velocity`,
  `freshness`, `er`, `weights`.
- Для постов без метрик `mode="no_metrics"`, `er=None`, `weights={}`.
- `virality_score()` сохранён как tuple-API `(score, confidence)`;
  новый `virality_breakdown()` возвращает ещё и компоненты.
- `score_post()` принимает необязательный `snapshots=`;
  `TrendService._rescore_all()` передаёт снимки и загружает их через
  `selectinload`, чтобы не было N+1.

### 15.3. Сравнение 15 demo-постов (text-only)

Старый baseline имел насыщение: 3 поста из 15 имели virality `100.0`.
Новая формула снижает среднее с `83.4` до `69.9`, максимум — до `89.0`;
насыщения у 100 нет.

| Пост | virality было → стало | trend было → стало |
|---|---:|---:|
| demo-001 | 100.0 → 87.6 | 83.6 → 76.4 |
| demo-002 | 100.0 → 89.0 | 76.5 → 70.1 |
| demo-003 | 100.0 → 86.5 | 76.9 → 69.1 |
| demo-004 | 98.4 → 78.0 | 79.8 → 67.9 |
| demo-005 | 99.5 → 80.5 | 76.2 → 65.2 |
| demo-006 | 92.3 → 78.2 | 67.8 → 59.6 |
| demo-007 | 84.2 → 70.0 | 68.6 → 60.3 |
| demo-008 | 72.2 → 62.6 | 54.9 → 49.3 |
| demo-009 | 75.6 → 60.6 | 69.0 → 60.3 |
| demo-010 | 72.6 → 59.4 | 61.4 → 53.8 |
| demo-011 | 76.7 → 65.9 | 70.9 → 64.7 |
| demo-012 | 64.3 → 55.5 | 54.9 → 49.8 |
| demo-013 | 71.9 → 60.4 | 62.3 → 55.6 |
| demo-014 | 77.6 → 59.8 | 71.9 → 61.6 |
| demo-015 | 65.3 → 54.9 | 57.2 → 51.2 |

Порядок изменился умеренно: demo-002 поднялся с 4-го на 2-е место,
demo-004 опустился со 2-го на 4-е; top-1 (demo-001) не изменился.
Снижение ожидаемо: старые посты теряют freshness, а lifetime velocity
больше не маскируется log-насыщением.

### 15.4. Проверки

- `python3 -m unittest discover -s tests -v` — **94 теста, OK**;
- `python3 -m compileall -q threads_trend_hunter tests run.py` — OK;
- `git diff --check` — OK;
- коммит не создавался; пользовательская БД и приложение не запускались.

### 15.5. Риски Stage 4

- `TrendSnapshot` не хранит quotes; в snapshot-дельте quotes = 0.
- Snapshot velocity зависит от истории: снимки создаются только при
  изменении метрик, поэтому у части постов будет lifetime fallback.
- Recency half-life 24 часа и `FRESHNESS_TAU = 72 часа` — выбранные
  параметры; их влияние проверено только на demo-постах.
- ER считается по `engagement_actions` без views; при `views < 50`
  компонент отсутствует, веса нормализуются.
- Сохранённые в БД `virality_score`/`trend_score` не пересчитываются сами
  при обновлении кода: новые значения появятся после следующего
  `_rescore_all()` при сборе трендов (см. KI-038).
- Реальные Threads API/OAuth/OpenAI по-прежнему не проверялись.
