"""APScheduler automation: publishing queue, parsing, token refresh, backups."""

from __future__ import annotations

import logging
from datetime import timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

from ..utils import utcnow
from ..integrations.threads_api import describe_api_error, redact_secrets
from .accounts import AccountService
from .backup import BackupService
from .publishing import PublishingService
from .rate_limits import note_rate_limit, rate_limit_remaining
from .settings import SettingsService
from .trends import TrendService

log = logging.getLogger("threads_trend_hunter.scheduler")

_SECRET_NAMES = (
    "openai_api_key",
    "threads_access_token",
    "threads_refresh_token",
    "threads_app_secret",
)


class SchedulerService:
    def __init__(
        self,
        settings: SettingsService,
        trends: TrendService,
        accounts: AccountService,
        publishing: PublishingService,
        backup: BackupService,
    ) -> None:
        self.settings = settings
        self.trends = trends
        self.accounts = accounts
        self.publishing = publishing
        self.backup = backup
        self.scheduler = BackgroundScheduler(
            timezone="UTC",
            job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 300},
        )
        self._started = False

    def _safe_error(self, exc: BaseException | str) -> str:
        """Return a log-safe, actionable error string with secrets redacted."""
        values: list[str] = []
        for name in _SECRET_NAMES:
            try:
                value = self.accounts.secrets.get(name)
            except Exception:  # noqa: BLE001 - optional secret source
                continue
            if value:
                values.append(str(value))
        return redact_secrets(describe_api_error(exc), *values)

    def start(self) -> None:
        if self._started:
            return
        try:
            recovered = self.publishing.recover_stale()
            if recovered:
                log.warning("Восстановлено прерванных публикаций: %d", recovered)
        except Exception as exc:  # noqa: BLE001
            log.warning("Не удалось проверить зависшие публикации: %s", exc)

        self.scheduler.add_job(
            self._process_due,
            IntervalTrigger(seconds=30),
            id="publishing_queue",
            name="Очередь публикаций",
            replace_existing=True,
        )
        self.scheduler.add_job(
            self._collect_trends,
            IntervalTrigger(minutes=max(10, self.settings.get_int("parser_interval_minutes", 60))),
            id="trend_collection",
            name="Сбор трендов",
            replace_existing=True,
            next_run_time=utcnow().replace(microsecond=0),
        )
        self.scheduler.add_job(
            self._sync_account,
            IntervalTrigger(hours=3),
            id="account_sync",
            name="Синхронизация аккаунта",
            replace_existing=True,
        )
        self.scheduler.add_job(
            self._refresh_token,
            IntervalTrigger(hours=24),
            id="token_refresh",
            name="Обновление токена",
            replace_existing=True,
            # Run once after startup so downtime past the expiry is handled
            # immediately; the job itself skips refresh when not needed.
            next_run_time=utcnow().replace(microsecond=0),
        )
        self.scheduler.add_job(
            self._backup,
            IntervalTrigger(hours=24),
            id="daily_backup",
            name="Резервная копия",
            replace_existing=True,
            next_run_time=utcnow().replace(microsecond=0) + timedelta(minutes=5),
        )
        self.scheduler.start()
        self._started = True
        log.info("Планировщик запущен")

    def shutdown(self) -> None:
        if self._started:
            self.scheduler.shutdown(wait=False)
            self._started = False
            log.info("Планировщик остановлен")

    def reschedule_parser(self, minutes: int) -> None:
        if not self._started:
            return
        self.settings.set("parser_interval_minutes", max(10, int(minutes)))
        self.scheduler.reschedule_job(
            "trend_collection",
            trigger=IntervalTrigger(minutes=max(10, int(minutes))),
        )
        log.info("Интервал парсинга: %d мин", minutes)

    def next_runs(self) -> list[dict]:
        if not self._started:
            return []
        result = []
        for job in self.scheduler.get_jobs():
            result.append(
                {
                    "id": job.id,
                    "name": job.name,
                    "next_run": job.next_run_time,
                }
            )
        return result

    # ------------------------------------------------------------------ jobs
    def _process_due(self) -> None:
        try:
            result = self.publishing.process_due()
            if any(result.values()):
                log.info("Очередь публикаций: %s", result)
        except Exception as exc:  # noqa: BLE001
            log.error("Ошибка обработки очереди: %s", self._safe_error(exc))

    def _collect_trends(self) -> None:
        if not self.settings.get_bool("parser_enabled", True):
            return
        if (
            not self.settings.get_bool("demo_mode", True)
            and not self.accounts.has_api_access()
        ):
            return
        if not self.settings.get_bool("demo_mode", True):
            remaining = rate_limit_remaining(self.settings)
            if remaining > 0:
                log.info(
                    "Сбор трендов приостановлен: лимит Threads API, осталось %.0f с",
                    remaining,
                )
                return
        try:
            result = self.trends.collect()
            fetched = getattr(result, "fetched", 0)
            inserted = getattr(result, "inserted", 0)
            errors = [
                self._safe_error(error)
                for error in (getattr(result, "errors", []) or [])
            ]
            if not errors:
                log.info(
                    "Автосбор трендов: получено %d, новых %d",
                    fetched,
                    inserted,
                )
            elif fetched > 0:
                log.warning(
                    "Автосбор трендов завершён частично: получено %d, новых %d; "
                    "ошибки: %s",
                    fetched,
                    inserted,
                    "; ".join(errors),
                )
            else:
                log.error(
                    "Автосбор трендов не удался: %s",
                    "; ".join(errors),
                )
        except Exception as exc:  # noqa: BLE001
            note_rate_limit(self.settings, exc)
            log.error("Ошибка автосбора трендов: %s", self._safe_error(exc))

    def _sync_account(self) -> None:
        if not self.accounts.has_api_access() or self.settings.get_bool("demo_mode", True):
            return
        remaining = rate_limit_remaining(self.settings)
        if remaining > 0:
            log.info(
                "Синхронизация аккаунта приостановлена: лимит Threads API, "
                "осталось %.0f с",
                remaining,
            )
            return
        try:
            self.accounts.sync_profile(demo=False)
            result = self.accounts.sync_own_posts(limit=50, with_insights=True)
            log.info("Автосинхронизация аккаунта: %s", result)
        except Exception as exc:  # noqa: BLE001
            note_rate_limit(self.settings, exc)
            log.error("Ошибка синхронизации аккаунта: %s", self._safe_error(exc))

    def _refresh_token(self) -> None:
        # Presence, not has_api_access(): an already expired token is exactly
        # what a refresh should try to recover.  Demo mode never calls Meta.
        if not self.accounts.has_token() or self.settings.get_bool("demo_mode", True):
            return
        remaining = rate_limit_remaining(self.settings)
        if remaining > 0:
            log.info(
                "Обновление токена приостановлено: лимит Threads API, осталось %.0f с",
                remaining,
            )
            return
        try:
            payload = self.accounts.refresh_token()
            if payload:
                log.info("Токен Threads обновлён заранее")
        except Exception as exc:  # noqa: BLE001
            log.warning("Не удалось обновить токен: %s", self._safe_error(exc))

    def _backup(self) -> None:
        try:
            self.backup.create(label="auto")
        except Exception as exc:  # noqa: BLE001
            log.error("Ошибка резервного копирования: %s", self._safe_error(exc))
