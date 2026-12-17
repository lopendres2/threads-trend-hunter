"""Scheduling and publishing through the official Threads API.

Safety rules:
* manual approval is the default;
* a publication can never be sent twice;
* demo publishing is visibly simulated and never resembles a real API call.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from ..db import Database
from ..integrations.demo import demo_publish
from ..integrations.threads_api import (
    ThreadsAPI,
    ThreadsAPIError,
    ThreadsAPIUncertainError,
    describe_api_error,
    redact_secrets,
)
from ..models import Account, GeneratedPost, OwnPost, Publication, TrendPost
from ..utils import as_utc, parse_datetime, utcnow
from .rate_limits import note_rate_limit, rate_limit_remaining
from .scoring import classify_format, classify_topic
from .settings import SettingsService

log = logging.getLogger("threads_trend_hunter.publishing")

PUBLICATION_STATUS_LABELS = {
    "scheduled": "Запланировано",
    "awaiting_approval": "Ждёт подтверждения",
    "publishing": "Публикуется",
    "published": "Опубликовано",
    "failed": "Ошибка",
    "cancelled": "Отменено",
    "uncertain": "Проверить в Threads",
}

UNCERTAIN_PUBLICATION_HINT = (
    "Результат публикации неизвестен. Проверьте публикацию непосредственно "
    "в Threads перед повторной отправкой. Автоматический повтор заблокирован."
)


def validate_threads_text(text: str) -> str:
    text = (text or "").strip()
    if not text:
        raise ValueError("Текст публикации пуст.")
    if len(text) > 500:
        raise ValueError(f"Текст длиннее 500 символов ({len(text)}).")
    return text


class PublishingService:
    def __init__(self, db: Database, settings: SettingsService, accounts) -> None:
        self.db = db
        self.settings = settings
        self.accounts = accounts
        self._lock = threading.Lock()

    def _safe_error(self, exc: BaseException | str) -> str:
        """Return an actionable error string with the Threads token redacted."""
        secrets = getattr(self.accounts, "secrets", None)
        token = secrets.get("threads_access_token") if secrets is not None else ""
        return redact_secrets(describe_api_error(exc), token or "")

    @staticmethod
    def _reject_uncertain(publication: Publication) -> None:
        """Block any state change that could resend a possibly published post."""
        if publication.status == "uncertain":
            raise ValueError(UNCERTAIN_PUBLICATION_HINT)

    # --------------------------------------------------------------- create
    def schedule(
        self,
        generated_post_id: int,
        scheduled_at: datetime,
        *,
        requires_manual_approval: bool | None = None,
    ) -> Publication:
        scheduled_at = as_utc(scheduled_at)
        if scheduled_at is None:
            raise ValueError("Не указана дата публикации.")
        with self._lock:
            with self.db.session() as session:
                post = session.get(GeneratedPost, generated_post_id)
                if post is None:
                    raise ValueError("Пост для публикации не найден.")
                if post.status == "rejected":
                    raise ValueError("Отклонённый пост нельзя запланировать.")
                if post.status == "published":
                    raise ValueError("Этот вариант уже опубликован.")
                if post.status == "publishing":
                    raise ValueError("Публикация уже выполняется.")
                if post.status == "uncertain":
                    raise ValueError(UNCERTAIN_PUBLICATION_HINT)
                text = validate_threads_text(post.text)
                trend = session.get(TrendPost, post.trend_post_id) if post.trend_post_id else None
                manual = (
                    self.settings.get_bool("require_manual_approval", True)
                    if requires_manual_approval is None
                    else requires_manual_approval
                )
                publication = session.scalar(
                    select(Publication).where(Publication.generated_post_id == post.id)
                )
                if publication is None:
                    publication = Publication(generated_post_id=post.id)
                    session.add(publication)
                else:
                    self._reject_uncertain(publication)
                    if publication.status == "published":
                        raise ValueError("Этот вариант уже опубликован.")
                    if publication.status == "publishing":
                        raise ValueError("Публикация уже выполняется.")
                publication.account_id = post.account_id
                publication.text = text
                publication.topic = trend.topic if trend else classify_topic(text)
                publication.format = classify_format(text)
                publication.status = "scheduled"
                publication.scheduled_at = scheduled_at
                publication.requires_manual_approval = manual
                publication.source = "demo" if self.settings.get_bool("demo_mode", True) else "threads_api"
                publication.attempts = 0
                publication.last_error = ""
                post.status = "scheduled"
                post.updated_at = utcnow()
                session.flush()
                session.expunge(publication)
                return publication

    def publish_now(self, generated_post_id: int) -> Publication:
        with self.db.session() as session:
            post = session.get(GeneratedPost, generated_post_id)
            if post is None:
                raise ValueError("Пост не найден.")
            if post.status == "rejected":
                raise ValueError("Отклонённый пост нельзя опубликовать.")
            publication = session.scalar(
                select(Publication).where(Publication.generated_post_id == post.id)
            )
            if publication is not None and publication.status == "published":
                raise ValueError("Этот пост уже опубликован.")
        publication = self.schedule(generated_post_id, utcnow())
        return self.publish_publication(publication.id)

    # --------------------------------------------------------------- publish
    def publish_publication(self, publication_id: int) -> Publication:
        with self._lock:
            with self.db.session() as session:
                publication = session.get(Publication, publication_id)
                if publication is None:
                    raise ValueError("Публикация не найдена.")
                self._reject_uncertain(publication)
                if publication.status == "published":
                    raise ValueError("Публикация уже выполнена.")
                if publication.status == "publishing":
                    raise ValueError("Публикация уже выполняется.")
                linked_post = None
                previous_post_status: str | None = None
                if publication.generated_post_id:
                    linked_post = session.get(
                        GeneratedPost, publication.generated_post_id
                    )
                    if linked_post is not None:
                        if linked_post.status == "rejected":
                            raise ValueError("Отклонённый пост нельзя опубликовать.")
                        previous_post_status = linked_post.status
                text = publication.text
                source = publication.source
                account_id = publication.account_id
                previous_attempts = publication.attempts or 0
                demo_mode = self.settings.get_bool("demo_mode", True)
                allow_demo_publish = self.settings.get_bool("allow_demo_publish", True)
                # API-4: after Meta answered 429 the scheduler pauses real API
                # calls.  A manual attempt must not bypass that window; the
                # publication stays queued instead of being marked failed.
                if not demo_mode and source != "demo":
                    remaining = rate_limit_remaining(self.settings)
                    if remaining > 0:
                        raise ThreadsAPIError(
                            "Threads API на паузе после превышения лимита. "
                            f"Повторите примерно через {int(remaining) + 1} с."
                        )
                publication.status = "publishing"
                publication.attempts = previous_attempts + 1
                publication.last_error = ""
                if linked_post is not None:
                    linked_post.status = "publishing"
                    linked_post.updated_at = utcnow()
            published_locally = False
            try:
                expected_source = "demo" if demo_mode else "threads_api"
                if source != expected_source:
                    raise ThreadsAPIError(
                        "Режим публикации изменился после планирования. "
                        "Перенесите публикацию, чтобы применить текущий режим."
                    )
                if demo_mode:
                    # Even a simulated publication must stay bound to a real
                    # account row: a deleted account must not silently publish.
                    self.accounts.resolve_publication_account(account_id, real=False)
                    if not allow_demo_publish:
                        raise ThreadsAPIError(
                            "Демо-публикация отключена в настройках. Подключите Threads API."
                        )
                    result = demo_publish(text)
                    self._save_published_result(
                        publication_id,
                        external_id=result["id"],
                        permalink=result["permalink"],
                        source="demo",
                        metrics=None,
                    )
                    published_locally = True
                    log.info("ДЕМО: публикация %s имитирована", publication_id)
                else:
                    # API-1: publish only as the account stored in the
                    # publication.  Missing/deleted/disconnected/mismatched
                    # accounts fail closed; never fall back to active_account().
                    account = self.accounts.resolve_publication_account(
                        account_id, real=True
                    )
                    api = self.accounts.api()
                    api_user_id = getattr(api, "user_id", None)
                    if api_user_id and api_user_id not in {
                        "me",
                        account.threads_user_id,
                    }:
                        raise ThreadsAPIError(
                            "Аккаунт Threads изменился во время публикации. "
                            "Отправка запрещена."
                        )
                    result = api.publish_text(text)
                    self._save_published_result(
                        publication_id,
                        external_id=result.media_id,
                        permalink=result.permalink,
                        source="threads_api",
                        metrics=result.raw,
                    )
                    published_locally = True
                    log.info("Пост опубликован в Threads: %s", result.media_id)
                return self.get(publication_id)  # type: ignore[return-value]
            except Exception as exc:
                if published_locally:
                    # The remote post and its local copy are already saved.
                    # Never downgrade a completed publication because a later
                    # read/log step failed.
                    log.warning(
                        "Публикация %s уже сохранена локально, ошибка после "
                        "успешной отправки: %s",
                        publication_id,
                        self._safe_error(exc),
                    )
                    raise
                rate_limited = (
                    isinstance(exc, ThreadsAPIError) and exc.is_rate_limited
                )
                if isinstance(exc, ThreadsAPIError):
                    note_rate_limit(self.settings, exc)
                safe_error = self._safe_error(exc)
                uncertain = (
                    isinstance(exc, ThreadsAPIError) and exc.uncertain
                )
                with self.db.session() as session:
                    publication = session.get(Publication, publication_id)
                    if publication:
                        if rate_limited:
                            # A 429 means Meta rejected the request before it
                            # could create a post.  Keep the publication queued
                            # and do not count this as a failed attempt, so it
                            # can be retried after the pause without manual
                            # rescheduling.  The generated post must stay in
                            # its previous state as well.
                            publication.status = "scheduled"
                            publication.attempts = previous_attempts
                            publication.last_error = safe_error[:2000]
                            if publication.generated_post_id:
                                post = session.get(
                                    GeneratedPost, publication.generated_post_id
                                )
                                if post:
                                    post.status = previous_post_status or "scheduled"
                                    post.updated_at = utcnow()
                        elif uncertain:
                            # The POST may have created a post in Threads, or
                            # Threads succeeded but the local OwnPost save
                            # failed.  Never retry automatically: require the
                            # user to verify the result in Threads first.
                            publication.status = "uncertain"
                            publication.last_error = (
                                f"{safe_error} {UNCERTAIN_PUBLICATION_HINT}"
                            )[:2000]
                            if publication.generated_post_id:
                                post = session.get(
                                    GeneratedPost, publication.generated_post_id
                                )
                                if post:
                                    post.status = "uncertain"
                        else:
                            publication.status = "failed"
                            publication.last_error = safe_error[:2000]
                            if publication.generated_post_id:
                                post = session.get(
                                    GeneratedPost, publication.generated_post_id
                                )
                                if post:
                                    post.status = "failed"
                if rate_limited:
                    log.warning(
                        "Публикация %s отложена из-за лимита Threads API: %s",
                        publication_id,
                        safe_error,
                    )
                elif uncertain:
                    log.warning(
                        "Публикация %s требует проверки в Threads: %s",
                        publication_id,
                        safe_error,
                    )
                else:
                    log.error(
                        "Публикация %s не удалась: %s", publication_id, safe_error
                    )
                raise

    def _mark_published(
        self,
        publication_id: int,
        *,
        external_id: str,
        permalink: str,
        source: str,
        metrics: dict | None,
    ) -> None:
        with self.db.session() as session:
            publication = session.get(Publication, publication_id)
            if publication is None:
                return
            publication.status = "published"
            publication.published_at = utcnow()
            publication.external_post_id = external_id
            publication.external_permalink = permalink
            publication.last_error = ""
            post = (
                session.get(GeneratedPost, publication.generated_post_id)
                if publication.generated_post_id
                else None
            )
            if post:
                post.status = "published"
                post.updated_at = utcnow()
            # Insert a lightweight own post now; metrics arrive on the next
            # official insights sync.  Bind it to the account that owned the
            # publication.  Never fall back to whichever account happens to be
            # active now: the user may have switched accounts, and a deleted
            # source account must not inherit another account's analytics.
            account = (
                session.get(Account, publication.account_id)
                if publication.account_id is not None
                else None
            )
            if account is not None:
                own = session.scalar(
                    select(OwnPost).where(
                        OwnPost.account_id == account.id,
                        OwnPost.external_id == external_id,
                    )
                )
                if own is None:
                    own = OwnPost(account_id=account.id, external_id=external_id)
                    session.add(own)
                own.text = publication.text
                own.permalink = permalink
                own.published_at = publication.published_at
                own.topic = publication.topic
                own.format = publication.format
                own.last_synced_at = utcnow()
                own.raw_json = {"source": source, "demo": source == "demo"}
                if metrics:
                    own.likes = metrics.get("likes")
                    own.replies = metrics.get("replies")
                    own.reposts = metrics.get("reposts")

    def _save_published_result(
        self,
        publication_id: int,
        *,
        external_id: str,
        permalink: str,
        source: str,
        metrics: dict | None,
    ) -> None:
        """Persist a remote success; a local failure must stay uncertain."""
        try:
            self._mark_published(
                publication_id,
                external_id=external_id,
                permalink=permalink,
                source=source,
                metrics=metrics,
            )
        except Exception as exc:  # noqa: BLE001
            raise ThreadsAPIUncertainError(
                "Threads принял публикацию, но локальное сохранение результата "
                f"не удалось: {self._safe_error(exc)}"
            ) from exc

    def process_due(self, *, now: datetime | None = None) -> dict[str, int]:
        now = as_utc(now) or utcnow()
        awaiting = published = failed = 0
        active = self.accounts.active_account()
        if active is None:
            log.info("Очередь публикаций: активный аккаунт не выбран")
            return {"awaiting": awaiting, "published": published, "failed": failed}
        active_account_id = active.id
        with self.db.session() as session:
            due = list(
                session.scalars(
                    select(Publication)
                    .where(
                        Publication.status == "scheduled",
                        Publication.scheduled_at <= now,
                        Publication.account_id == active_account_id,
                    )
                    .order_by(Publication.scheduled_at)
                    .limit(50)
                ).all()
            )
            for publication in due:
                post = (
                    session.get(GeneratedPost, publication.generated_post_id)
                    if publication.generated_post_id
                    else None
                )
                if post is not None and post.status == "rejected":
                    publication.status = "cancelled"
                    publication.last_error = "Пост отклонён."
                    continue
                # The per-publication manual flag always wins.  The global
                # auto-publish switch is an additional safety gate: without it,
                # even a publication marked "automatic" waits for a human.
                if publication.requires_manual_approval or not self.settings.get_bool(
                    "auto_publish_enabled", False
                ):
                    publication.status = "awaiting_approval"
                    if post:
                        post.status = "awaiting_approval"
                    awaiting += 1
        if awaiting:
            log.info("Ожидают ручного подтверждения: %d", awaiting)

        if not self.settings.get_bool("demo_mode", True):
            remaining = rate_limit_remaining(self.settings)
            if remaining > 0:
                log.info(
                    "Публикации приостановлены: лимит Threads API, осталось %.0f с",
                    remaining,
                )
                return {"awaiting": awaiting, "published": published, "failed": failed}

        if not self.settings.get_bool("auto_publish_enabled", False):
            return {"awaiting": awaiting, "published": published, "failed": failed}

        with self.db.session() as session:
            ids = list(
                session.scalars(
                    select(Publication.id).where(
                        Publication.status == "scheduled",
                        Publication.scheduled_at <= now,
                        Publication.account_id == active_account_id,
                    )
                ).all()
            )
        demo_mode = self.settings.get_bool("demo_mode", True)
        for publication_id in ids:
            # The window may have been recorded by an earlier publication in
            # this loop, not only before process_due() started.  Re-check it so
            # a 429 cannot cascade through the whole due queue.
            if not demo_mode:
                remaining = rate_limit_remaining(self.settings)
                if remaining > 0:
                    log.info(
                        "Публикации приостановлены: лимит Threads API, осталось %.0f с",
                        remaining,
                    )
                    break
            try:
                self.publish_publication(publication_id)
                published += 1
            except ThreadsAPIError as exc:
                if exc.is_rate_limited:
                    # The publication itself was restored to scheduled by
                    # publish_publication(); stop before touching the rest of
                    # the queue and do not report this as a failed publication.
                    log.info(
                        "Публикации приостановлены после ответа 429 Threads API"
                    )
                    break
                failed += 1
            except Exception:
                failed += 1
        return {"awaiting": awaiting, "published": published, "failed": failed}

    def approve(self, publication_id: int) -> Publication:
        return self.publish_publication(publication_id)

    def cancel(self, publication_id: int) -> None:
        with self.db.session() as session:
            publication = session.get(Publication, publication_id)
            if publication is None:
                raise ValueError("Публикация не найдена.")
            self._reject_uncertain(publication)
            if publication.status == "published":
                raise ValueError("Опубликованный пост нельзя отменить из очереди.")
            if publication.status == "publishing":
                raise ValueError("Публикация уже выполняется.")
            publication.status = "cancelled"
            publication.last_error = ""
            if publication.generated_post_id:
                post = session.get(GeneratedPost, publication.generated_post_id)
                if post:
                    post.status = "saved"
                    post.updated_at = utcnow()

    def reschedule(self, publication_id: int, scheduled_at: datetime) -> Publication:
        scheduled_at = as_utc(scheduled_at)
        if scheduled_at is None:
            raise ValueError("Не указана дата.")
        with self.db.session() as session:
            publication = session.get(Publication, publication_id)
            if publication is None:
                raise ValueError("Публикация не найдена.")
            self._reject_uncertain(publication)
            if publication.status == "published":
                raise ValueError("Опубликованный пост нельзя перенести.")
            if publication.status == "publishing":
                raise ValueError("Публикация выполняется.")
            post = None
            if publication.generated_post_id:
                post = session.get(GeneratedPost, publication.generated_post_id)
                if post is not None:
                    if post.status == "rejected":
                        raise ValueError("Отклонённый пост нельзя перенести.")
                    if post.status == "published":
                        raise ValueError("Опубликованный пост нельзя перенести.")
                    if post.status == "publishing":
                        raise ValueError("Публикация выполняется.")
                    if post.status == "uncertain":
                        raise ValueError(UNCERTAIN_PUBLICATION_HINT)
            publication.status = "scheduled"
            publication.scheduled_at = scheduled_at
            publication.source = (
                "demo" if self.settings.get_bool("demo_mode", True) else "threads_api"
            )
            publication.last_error = ""
            if post is not None:
                # Pick up edits made in the library/generator while the
                # publication was failed or cancelled.
                text = validate_threads_text(post.text)
                trend = (
                    session.get(TrendPost, post.trend_post_id)
                    if post.trend_post_id
                    else None
                )
                publication.text = text
                publication.topic = trend.topic if trend else classify_topic(text)
                publication.format = classify_format(text)
                post.status = "scheduled"
            session.flush()
            session.expunge(publication)
            return publication

    def update_text(self, publication_id: int, text: str) -> Publication:
        text = validate_threads_text(text)
        with self.db.session() as session:
            publication = session.get(Publication, publication_id)
            if publication is None:
                raise ValueError("Публикация не найдена.")
            self._reject_uncertain(publication)
            if publication.status in {"published", "publishing"}:
                raise ValueError("Текст уже опубликованного поста нельзя изменить.")
            publication.text = text
            if publication.generated_post_id:
                post = session.get(GeneratedPost, publication.generated_post_id)
                if post:
                    post.text = text
                    post.updated_at = utcnow()
            session.flush()
            session.expunge(publication)
            return publication

    # --------------------------------------------------------------- queries
    def get(self, publication_id: int) -> Publication | None:
        with self.db.session() as session:
            return session.get(Publication, publication_id)

    def for_generated_post(self, generated_post_id: int) -> Publication | None:
        with self.db.session() as session:
            return session.scalar(
                select(Publication).where(Publication.generated_post_id == generated_post_id)
            )

    def list_publications(
        self,
        *,
        statuses: list[str] | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 200,
    ) -> list[Publication]:
        with self.db.session() as session:
            stmt = select(Publication)
            if statuses:
                stmt = stmt.where(Publication.status.in_(statuses))
            if since:
                stmt = stmt.where(Publication.scheduled_at >= as_utc(since))
            if until:
                stmt = stmt.where(Publication.scheduled_at <= as_utc(until))
            return list(
                session.scalars(stmt.order_by(Publication.scheduled_at.desc()).limit(limit)).all()
            )

    def queue(self, limit: int = 100) -> list[Publication]:
        return self.list_publications(
            statuses=["scheduled", "awaiting_approval", "publishing"],
            limit=limit,
        )

    def upcoming(self, limit: int = 5) -> list[Publication]:
        with self.db.session() as session:
            return list(
                session.scalars(
                    select(Publication)
                    .where(Publication.status.in_(["scheduled", "awaiting_approval"]))
                    .order_by(Publication.scheduled_at)
                    .limit(limit)
                ).all()
            )

    def recent_published(self, limit: int = 10) -> list[Publication]:
        with self.db.session() as session:
            return list(
                session.scalars(
                    select(Publication)
                    .where(Publication.status == "published")
                    .order_by(Publication.published_at.desc())
                    .limit(limit)
                ).all()
            )

    def counts(self) -> dict[str, int]:
        with self.db.session() as session:
            rows = dict(
                session.execute(
                    select(Publication.status, func.count(Publication.id)).group_by(
                        Publication.status
                    )
                ).all()
            )
        return {str(key): int(value) for key, value in rows.items()}

    def calendar_dates(self, year: int, month: int) -> dict[int, list[str]]:
        start = datetime(year, month, 1)
        if month == 12:
            end = datetime(year + 1, 1, 1)
        else:
            end = datetime(year, month + 1, 1)
        with self.db.session() as session:
            items = list(
                session.scalars(
                    select(Publication)
                    .where(
                        Publication.scheduled_at >= start,
                        Publication.scheduled_at < end,
                        Publication.status.in_(["scheduled", "awaiting_approval", "published"]),
                    )
                    .order_by(Publication.scheduled_at)
                ).all()
            )
        result: dict[int, list[str]] = {}
        for item in items:
            if item.scheduled_at:
                result.setdefault(item.scheduled_at.day, []).append(item.status)
        return result

    def recover_stale(self, older_than_minutes: int = 20) -> int:
        threshold = utcnow() - timedelta(minutes=older_than_minutes)
        recovered = 0
        with self.db.session() as session:
            stale = list(
                session.scalars(
                    select(Publication).where(
                        Publication.status == "publishing",
                        Publication.updated_at < threshold,
                    )
                ).all()
            )
            for publication in stale:
                # A process may have died after Threads accepted the POST but
                # before the local result was saved.  Treat it as uncertain, not
                # failed, so the scheduler can never resend it automatically.
                publication.status = "uncertain"
                publication.last_error = (
                    f"Публикация была прервана. {UNCERTAIN_PUBLICATION_HINT}"
                )
                if publication.generated_post_id:
                    post = session.get(GeneratedPost, publication.generated_post_id)
                    if post is not None:
                        post.status = "uncertain"
                        post.updated_at = utcnow()
                recovered += 1
        return recovered
