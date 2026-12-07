"""Composition root: one place that wires the modular backend together."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from .config import AppConfig, SecretStore
from .db import Database
from .logging_setup import setup_logging
from .services.accounts import AccountService
from .services.ai import AIService
from .services.analytics import AnalyticsService
from .services.backup import BackupService
from .services.generation import GenerationService
from .services.publishing import PublishingService
from .services.scheduler import SchedulerService
from .services.settings import SettingsService
from .services.trends import TrendService

log = logging.getLogger("threads_trend_hunter.app")


@dataclass
class AppContext:
    config: AppConfig
    db: Database
    settings: SettingsService
    secrets: SecretStore
    accounts: AccountService
    ai: AIService
    trends: TrendService
    generation: GenerationService
    publishing: PublishingService
    analytics: AnalyticsService
    backup: BackupService
    scheduler: SchedulerService
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger("threads_trend_hunter"))

    def bootstrap_demo(self) -> None:
        if not self.settings.get_bool("demo_mode", True):
            return
        account = self.accounts.ensure_demo_account()
        if not self.trends.counts().get("total"):
            try:
                self.trends.collect()
            except Exception as exc:  # noqa: BLE001
                log.warning("Не удалось заполнить демо-тренды: %s", exc)
        if self.accounts.latest_analysis(account.id) is None:
            try:
                self.accounts.analyze_account(self.ai)
            except Exception as exc:  # noqa: BLE001
                log.warning("Не удалось создать стартовый анализ: %s", exc)

    def shutdown(self) -> None:
        self.scheduler.shutdown()
        self.db.dispose()


def create_context(data_dir: str | Path | None = None, *, test_mode: bool = False) -> AppContext:
    config = AppConfig(Path(data_dir) if data_dir else AppConfig().data_dir)
    config.ensure_dirs()
    logger = setup_logging(config.log_file, logging.DEBUG if test_mode else logging.INFO)
    db = Database(config.db_url)
    db.create_all()
    settings = SettingsService(db)
    secrets = SecretStore()
    accounts = AccountService(db, settings, secrets)
    ai = AIService(settings, secrets)
    trends = TrendService(db, settings, accounts, ai)
    generation = GenerationService(db, settings, ai, accounts)
    publishing = PublishingService(db, settings, accounts)
    analytics = AnalyticsService(db, settings, accounts, trends, generation, publishing)
    backup = BackupService(db, config)
    scheduler = SchedulerService(settings, trends, accounts, publishing, backup)
    context = AppContext(
        config=config,
        db=db,
        settings=settings,
        secrets=secrets,
        accounts=accounts,
        ai=ai,
        trends=trends,
        generation=generation,
        publishing=publishing,
        analytics=analytics,
        backup=backup,
        scheduler=scheduler,
        logger=logger,
    )
    log.info("Данные приложения: %s", config.data_dir)
    return context
