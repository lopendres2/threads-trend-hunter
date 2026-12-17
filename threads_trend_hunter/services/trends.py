"""Collection, deduplication, AI enrichment and querying of trend posts."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import selectinload

from ..db import Database
from ..integrations.demo import demo_trend_items
from ..integrations.threads_api import (
    ThreadsAPI,
    ThreadsAPIError,
    describe_api_error,
)
from ..models import SyncRun, TrendPost, TrendSnapshot
from ..utils import age_hours, parse_datetime, utcnow
from .ai import AIService
from .rate_limits import note_rate_limit
from .scoring import (
    ENGAGEMENT_WEIGHTS,
    TOPIC_LABELS,
    classify_topic,
    engagement_velocity,
    score_post,
)
from .settings import SettingsService

log = logging.getLogger("threads_trend_hunter.trends")


@dataclass(slots=True)
class CollectResult:
    fetched: int
    inserted: int
    updated: int
    scored: int
    message: str
    errors: list[str]

    @property
    def outcome(self) -> str:
        """Classify a cycle without losing a partial result."""
        if not self.errors:
            return "success"
        return "partial" if self.fetched > 0 else "failed"


class TrendService:
    def __init__(
        self,
        db: Database,
        settings: SettingsService,
        accounts,
        ai: AIService,
    ) -> None:
        self.db = db
        self.settings = settings
        self.accounts = accounts
        self.ai = ai

    # --------------------------------------------------------------- collect
    def collect(self, *, keywords: list[str] | None = None) -> CollectResult:
        demo = self.settings.get_bool("demo_mode", True)
        period_days = max(1, min(self.settings.get_int("collect_period_days", 7), 365))
        since = utcnow() - timedelta(days=period_days)
        keywords = keywords or self.settings.get_list("keywords")
        search_type = str(self.settings.get("collect_search_type", "TOP")).upper()
        limit = max(1, min(self.settings.get_int("collect_limit", 50), 100))
        errors: list[str] = []
        raw_items: list[dict[str, Any]] = []

        run_id = self._start_run("trends")
        try:
            if demo or not self.accounts.has_api_access():
                if not demo:
                    raise ThreadsAPIError(
                        "Нет доступа к Threads API. Включите демо-режим или подключите аккаунт."
                    )
                # Keep all demo ages so the 24h / 7d / 30d filters are testable.
                raw_items = demo_trend_items()
                message = "Демо-режим: загружены синтетические примеры. Они не являются реальными постами."
            else:
                api = self.accounts.api()
                for keyword in keywords:
                    try:
                        items = api.search_posts(
                            keyword,
                            search_type=search_type,
                            since=since,
                            limit=limit,
                        )
                        for rank, item in enumerate(items, 1):
                            row = dict(item)
                            row["keyword"] = keyword
                            row["search_rank"] = rank
                            row["search_type"] = search_type
                            row["source"] = "threads_api"
                            raw_items.append(row)
                        log.info("Keyword «%s»: %d постов", keyword, len(items))
                    except ThreadsAPIError as exc:
                        note_rate_limit(self.settings, exc)
                        message = f"{keyword}: {describe_api_error(exc)}"
                        errors.append(message)
                        log.warning(
                            "Ошибка сбора по «%s» (попыток: %d): %s",
                            keyword,
                            exc.attempts,
                            exc,
                        )
                        if exc.is_rate_limited:
                            # Meta applies the limit to the whole app; further
                            # keywords in this cycle would only extend the pause.
                            break
                message = (
                    f"Собрано через официальный Threads API: {len(raw_items)} результатов."
                )
                if errors:
                    message += f" Ошибок: {len(errors)}."

            inserted, updated = self._upsert(raw_items)
            scored = self._rescore_all()
            self._enrich_with_ai()
            self.settings.set("last_trend_sync", utcnow().isoformat())
            self._finish_run(
                run_id, "ok" if not errors or raw_items else "error",
                len(raw_items), inserted, updated, message,
            )
            return CollectResult(
                fetched=len(raw_items),
                inserted=inserted,
                updated=updated,
                scored=scored,
                message=message,
                errors=errors,
            )
        except Exception as exc:
            if isinstance(exc, ThreadsAPIError):
                note_rate_limit(self.settings, exc)
            self._finish_run(
                run_id, "error", len(raw_items), 0, 0, describe_api_error(exc)
            )
            raise

    def _upsert(self, items: list[dict[str, Any]]) -> tuple[int, int]:
        inserted = updated = 0
        seen: set[str] = set()
        now = utcnow()
        with self.db.session() as session:
            for item in items:
                external_id = str(item.get("id") or "").strip()
                if not external_id or external_id in seen:
                    continue
                seen.add(external_id)
                text = str(item.get("text") or "").strip()
                if not text:
                    continue
                trend = session.scalar(
                    select(TrendPost).where(TrendPost.external_id == external_id)
                )
                is_new = trend is None
                if trend is None:
                    trend = TrendPost(external_id=external_id)
                    session.add(trend)
                    inserted += 1
                else:
                    updated += 1
                trend.source = str(item.get("source") or "threads_api")
                trend.author_username = str(item.get("username") or "")
                trend.author_name = str(item.get("author_name") or item.get("username") or "")
                trend.text = text
                trend.permalink = str(item.get("permalink") or "")
                trend.topic_tag = str(item.get("topic_tag") or "")
                trend.source_keyword = str(item.get("keyword") or "")
                trend.search_type = str(item.get("search_type") or "TOP")
                trend.search_rank = item.get("search_rank")
                trend.published_at = parse_datetime(item.get("timestamp"))
                trend.last_seen_at = now
                likes = _optional_int(item.get("likes"))
                replies = _optional_int(item.get("replies"))
                reposts = _optional_int(item.get("reposts"))
                quotes = _optional_int(item.get("quotes"))
                views = _optional_int(item.get("views"))
                metrics_changed = (
                    trend.likes != likes
                    or trend.replies != replies
                    or trend.reposts != reposts
                    or trend.quotes != quotes
                    or trend.views != views
                )
                trend.likes = likes
                trend.replies = replies
                trend.reposts = reposts
                trend.quotes = quotes
                trend.views = views
                trend.has_metrics = any(
                    value is not None for value in (likes, replies, reposts, quotes, views)
                )
                trend.metrics_source = str(
                    item.get("metrics_source")
                    or ("threads_keyword_search" if not trend.has_metrics else "api")
                )
                trend.raw_json = item
                if is_new:
                    trend.topic = classify_topic(text, trend.topic_tag)
                if metrics_changed and trend.has_metrics:
                    trend.snapshots.append(
                        TrendSnapshot(
                            likes=likes,
                            replies=replies,
                            reposts=reposts,
                            views=views,
                        )
                    )
            session.flush()
        return inserted, updated

    def _rescore_all(self) -> int:
        now = utcnow()
        count = 0
        with self.db.session() as session:
            trends = session.scalars(
                select(TrendPost)
                .options(selectinload(TrendPost.snapshots))
                .where(TrendPost.is_hidden.is_(False))
            ).all()
            for trend in trends:
                result = score_post(
                    trend.text,
                    trend.topic_tag,
                    trend.source_keyword,
                    likes=trend.likes,
                    replies=trend.replies,
                    reposts=trend.reposts,
                    quotes=trend.quotes,
                    views=trend.views,
                    published_at=trend.published_at,
                    search_rank=trend.search_rank,
                    now=now,
                    snapshots=trend.snapshots,
                )
                trend.topic = result.topic
                trend.relevance_score = result.relevance
                trend.virality_score = result.virality
                trend.trend_score = result.trend_score
                trend.confidence = result.confidence
                count += 1
        return count

    def _enrich_with_ai(self) -> None:
        if not self.ai.configured:
            return
        with self.db.session() as session:
            trends = session.scalars(
                select(TrendPost)
                .where(TrendPost.is_hidden.is_(False))
                .order_by(TrendPost.trend_score.desc())
                .limit(12)
            ).all()
            if not trends:
                return
            enrichment = self.ai.analyze_trends(list(trends))
            if not enrichment:
                return
            for trend in trends:
                data = enrichment.get(trend.id)
                if not data:
                    continue
                topic = str(data.get("topic") or "").strip()
                if topic in TOPIC_LABELS:
                    trend.topic = topic
                try:
                    ai_relevance = max(0.0, min(100.0, float(data.get("relevance", 0))))
                except (TypeError, ValueError):
                    ai_relevance = trend.relevance_score
                trend.relevance_score = round(
                    trend.relevance_score * 0.55 + ai_relevance * 0.45, 1
                )
                why = str(data.get("why") or "").strip()
                angle = str(data.get("audience_angle") or "").strip()
                trend.ai_notes = " ".join(part for part in (why, angle) if part)
                trend.trend_score = round(
                    trend.virality_score * 0.58 + trend.relevance_score * 0.42, 1
                )

    # --------------------------------------------------------------- queries
    def set_keywords(self, queries: list[str]) -> list[str]:
        """Apply explicitly confirmed search queries (max 20, deduplicated)."""
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in queries or []:
            text = " ".join(str(raw or "").strip().split())
            if not text:
                continue
            text = text[:120].strip()
            key = text.casefold()
            if not text or key in seen:
                continue
            seen.add(key)
            cleaned.append(text)
            if len(cleaned) >= 20:
                break
        if not cleaned:
            raise ValueError("Добавьте хотя бы один поисковый запрос.")
        self.settings.set("keywords", cleaned)
        return cleaned

    def list_trends(
        self,
        *,
        period_hours: int | None = None,
        topic: str | None = None,
        source: str | None = None,
        query: str = "",
        sort: str = "score",
        limit: int = 100,
        include_hidden: bool = False,
        saved_only: bool = False,
        min_relevance: float | None = None,
        include_demo: bool = True,
    ) -> list[TrendPost]:
        with self.db.session() as session:
            stmt = select(TrendPost)
            if not include_hidden:
                stmt = stmt.where(TrendPost.is_hidden.is_(False))
            if period_hours:
                stmt = stmt.where(
                    TrendPost.published_at >= utcnow() - timedelta(hours=period_hours)
                )
            if min_relevance is not None:
                stmt = stmt.where(TrendPost.relevance_score >= min_relevance)
            if topic and topic != "all":
                stmt = stmt.where(TrendPost.topic == topic)
            if source and source != "all":
                stmt = stmt.where(TrendPost.source == source)
            elif not include_demo:
                stmt = stmt.where(TrendPost.source != "demo")
            if query:
                pattern = f"%{query.strip()}%"
                stmt = stmt.where(
                    or_(
                        TrendPost.text.ilike(pattern),
                        TrendPost.author_username.ilike(pattern),
                    )
                )
            if saved_only:
                stmt = stmt.where(TrendPost.is_saved.is_(True))
            engagement_expr = sum(
                func.coalesce(getattr(TrendPost, name), 0) * weight
                for name, weight in ENGAGEMENT_WEIGHTS.items()
            )
            order = {
                "score": TrendPost.trend_score.desc(),
                "recent": TrendPost.published_at.desc(),
                "engagement": engagement_expr.desc(),
                "relevance": TrendPost.relevance_score.desc(),
            }.get(sort, TrendPost.trend_score.desc())
            stmt = stmt.order_by(order, TrendPost.collected_at.desc()).limit(limit)
            return list(session.scalars(stmt).all())

    def get(self, trend_id: int) -> TrendPost | None:
        with self.db.session() as session:
            return session.get(TrendPost, trend_id)

    def snapshot_velocity(
        self, trend: TrendPost, *, now: datetime | None = None
    ) -> float:
        """Snapshot-based engagement velocity for an attached TrendPost."""
        return engagement_velocity(
            trend.snapshots,
            likes=trend.likes,
            replies=trend.replies,
            reposts=trend.reposts,
            quotes=trend.quotes,
            views=trend.views,
            published_at=trend.published_at,
            now=now,
        )

    def top_trends(self, limit: int = 5, period_hours: int = 24 * 7) -> list[TrendPost]:
        return self.list_trends(period_hours=period_hours, limit=limit)

    def toggle_saved(self, trend_id: int) -> bool:
        with self.db.session() as session:
            trend = session.get(TrendPost, trend_id)
            if trend is None:
                return False
            trend.is_saved = not trend.is_saved
            session.flush()
            return trend.is_saved

    def counts(
        self, period_hours: int | None = None, *, include_demo: bool = True
    ) -> dict[str, int]:
        conditions = []
        if period_hours:
            conditions.append(
                TrendPost.published_at >= utcnow() - timedelta(hours=period_hours)
            )
        if not include_demo:
            conditions.append(TrendPost.source != "demo")
        with self.db.session() as session:
            all_count = (
                session.scalar(
                    select(func.count(TrendPost.id)).where(*conditions)
                )
                or 0
            )
            hot = session.scalar(
                select(func.count(TrendPost.id)).where(
                    TrendPost.trend_score >= 55,
                    TrendPost.is_hidden.is_(False),
                    *conditions,
                )
            ) or 0
            saved = session.scalar(
                select(func.count(TrendPost.id)).where(
                    TrendPost.is_saved.is_(True), *conditions
                )
            ) or 0
            sources = dict(
                session.execute(
                    select(TrendPost.source, func.count(TrendPost.id))
                    .where(*conditions)
                    .group_by(TrendPost.source)
                ).all()
            )
            topics = session.execute(
                select(TrendPost.topic, func.count(TrendPost.id))
                .where(TrendPost.is_hidden.is_(False), *conditions)
                .group_by(TrendPost.topic)
                .order_by(func.count(TrendPost.id).desc())
                .limit(8)
            ).all()
        return {
            "total": all_count,
            "hot": int(hot),
            "saved": int(saved),
            "demo": int(sources.get("demo", 0)),
            "api": int(sources.get("threads_api", 0)),
            "topics": [{"topic": row[0], "count": int(row[1])} for row in topics],
        }

    def topics(self) -> list[tuple[str, str]]:
        with self.db.session() as session:
            rows = session.execute(
                select(TrendPost.topic, func.count(TrendPost.id))
                .group_by(TrendPost.topic)
                .order_by(func.count(TrendPost.id).desc())
            ).all()
        result = [("all", "Все темы")]
        for topic, count in rows:
            if topic:
                result.append((topic, f"{TOPIC_LABELS.get(topic, topic)} · {count}"))
        return result

    # ---------------------------------------------------------------- helpers
    def _start_run(self, run_type: str) -> int:
        with self.db.session() as session:
            run = SyncRun(run_type=run_type)
            session.add(run)
            session.flush()
            return run.id

    def _finish_run(
        self, run_id: int, status: str, fetched: int, inserted: int, updated: int, message: str
    ) -> None:
        with self.db.session() as session:
            run = session.get(SyncRun, run_id)
            if run:
                run.status = status
                run.fetched = fetched
                run.inserted = inserted
                run.updated = updated
                run.message = message[:2000]
                run.finished_at = utcnow()


def _optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None
