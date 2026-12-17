"""Persistence and editing of AI-generated Threads variants."""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select, update
from sqlalchemy.orm import contains_eager

from ..db import Database
from ..models import Account, AccountAnalysis, GeneratedPost, Publication, TrendPost
from ..utils import utcnow
from .ai import AIService
from .scoring import classify_format
from .settings import SettingsService

log = logging.getLogger("threads_trend_hunter.generation")

VARIANT_STATUS_LABELS = {
    "draft": "Черновик",
    "saved": "Сохранён",
    "selected": "Выбран",
    "scheduled": "Запланирован",
    "awaiting_approval": "Ждёт подтверждения",
    "publishing": "Публикуется",
    "published": "Опубликован",
    "failed": "Ошибка",
    "rejected": "Отклонён",
    "cancelled": "Отменён",
    "uncertain": "Проверить в Threads",
}

# Only drafts and rejected variants are safe to remove from the library.
DELETABLE_STATUSES = frozenset({"draft", "rejected"})
LOCKED_EDIT_STATUSES = frozenset({"published", "publishing", "uncertain"})


class GenerationService:
    def __init__(
        self,
        db: Database,
        settings: SettingsService,
        ai: AIService,
        accounts,
    ) -> None:
        self.db = db
        self.settings = settings
        self.ai = ai
        self.accounts = accounts

    def generate(self, trend_id: int, *, count: int = 3) -> list[GeneratedPost]:
        account = self.accounts.active_account()
        account_id = account.id if account else None
        with self.db.session() as session:
            trend = session.get(TrendPost, trend_id)
            if trend is None:
                raise ValueError("Тренд не найден.")
            analysis = None
            if account_id is not None:
                analysis = session.scalars(
                    select(AccountAnalysis)
                    .where(AccountAnalysis.account_id == account_id)
                    .order_by(
                        AccountAnalysis.created_at.desc(),
                        AccountAnalysis.id.desc(),
                    )
                    .limit(1)
                ).first()
            # Close the read transaction before the network AI call.  The
            # detached objects contain everything the prompt needs.
            trend_snapshot = (trend.text, trend.topic, trend.ai_notes)
            session.expunge(trend)
            if analysis is not None:
                session.expunge(analysis)

        variants = self.ai.generate_variants(trend, analysis, count=count)
        generation_key = uuid.uuid4().hex[:12]

        with self.db.session() as session:
            stored_trend = session.get(TrendPost, trend_id)
            if stored_trend is None:
                raise ValueError(
                    "Тренд был удалён во время генерации. Варианты не сохранены."
                )
            if (stored_trend.text, stored_trend.topic, stored_trend.ai_notes) != trend_snapshot:
                raise ValueError(
                    "Тренд изменился во время генерации. Варианты не сохранены."
                )
            if account_id is not None and session.get(Account, account_id) is None:
                # The account disappeared while the AI request was running.
                # Keep the generated text, but do not reference a missing row.
                account_id = None
            posts: list[GeneratedPost] = []
            for index, variant in enumerate(variants, 1):
                post = GeneratedPost(
                    trend_post_id=stored_trend.id,
                    account_id=account_id,
                    variant_index=index,
                    generation_key=generation_key,
                    text=variant.text,
                    angle=variant.angle,
                    rationale=variant.rationale,
                    status="draft",
                    ai_model=self.ai.model if variant.source == "ai" else "локальный шаблон",
                    source=variant.source,
                    originality_score=variant.originality,
                )
                session.add(post)
                posts.append(post)
            session.flush()
            for post in posts:
                session.expunge(post)
            return posts

    def get(self, post_id: int) -> GeneratedPost | None:
        with self.db.session() as session:
            return session.get(GeneratedPost, post_id)

    def list_for_trend(self, trend_id: int, *, generation_key: str | None = None) -> list[GeneratedPost]:
        with self.db.session() as session:
            stmt = select(GeneratedPost).where(GeneratedPost.trend_post_id == trend_id)
            if generation_key:
                stmt = stmt.where(GeneratedPost.generation_key == generation_key)
            return list(
                session.scalars(
                    stmt.order_by(GeneratedPost.created_at.desc(), GeneratedPost.variant_index)
                ).all()
            )

    def latest_batch(self, trend_id: int) -> list[GeneratedPost]:
        with self.db.session() as session:
            latest = session.scalars(
                select(GeneratedPost)
                .where(GeneratedPost.trend_post_id == trend_id)
                .order_by(GeneratedPost.created_at.desc())
                .limit(1)
            ).first()
            if latest is None:
                return []
            return list(
                session.scalars(
                    select(GeneratedPost)
                    .where(
                        GeneratedPost.trend_post_id == trend_id,
                        GeneratedPost.generation_key == latest.generation_key,
                    )
                    .order_by(GeneratedPost.variant_index)
                ).all()
            )

    def recent(self, limit: int = 30) -> list[GeneratedPost]:
        with self.db.session() as session:
            return list(
                session.scalars(
                    select(GeneratedPost)
                    .order_by(GeneratedPost.created_at.desc())
                    .limit(limit)
                ).all()
            )

    def saved(self, limit: int = 100) -> list[GeneratedPost]:
        with self.db.session() as session:
            return list(
                session.scalars(
                    select(GeneratedPost)
                    .where(GeneratedPost.status.in_(["saved", "selected"]))
                    .order_by(GeneratedPost.updated_at.desc())
                    .limit(limit)
                ).all()
            )

    def library(
        self,
        *,
        query: str = "",
        status: str | None = None,
        source: str | None = None,
        limit: int = 200,
    ) -> list[GeneratedPost]:
        """Return ideas with their source trend and publication in one query."""
        text = (query or "").strip()
        limit = max(1, min(int(limit), 500))
        with self.db.session() as session:
            stmt = (
                select(GeneratedPost)
                .outerjoin(TrendPost, GeneratedPost.trend_post_id == TrendPost.id)
                .outerjoin(
                    Publication, Publication.generated_post_id == GeneratedPost.id
                )
                .options(
                    contains_eager(GeneratedPost.trend),
                    contains_eager(GeneratedPost.publication),
                )
            )
            if text:
                stmt = stmt.where(GeneratedPost.text.ilike(f"%{text}%"))
            if status:
                stmt = stmt.where(GeneratedPost.status == status)
            if source:
                stmt = stmt.where(GeneratedPost.source == source)
            stmt = stmt.order_by(
                GeneratedPost.updated_at.desc(), GeneratedPost.id.desc()
            ).limit(limit)
            return list(session.scalars(stmt).unique().all())

    def library_counts(self) -> dict[str, int]:
        """Return the number of ideas for every supported status plus the total."""
        counts = {status: 0 for status in VARIANT_STATUS_LABELS}
        with self.db.session() as session:
            rows = session.execute(
                select(GeneratedPost.status, func.count(GeneratedPost.id)).group_by(
                    GeneratedPost.status
                )
            ).all()
        for status, count in rows:
            counts[str(status)] = int(count)
        counts["total"] = sum(int(count) for _status, count in rows)
        return counts

    def update_text(self, post_id: int, text: str, *, status: str | None = None) -> GeneratedPost:
        text = text.strip()
        if not text:
            raise ValueError("Текст поста не может быть пустым.")
        if len(text) > 500:
            raise ValueError("Threads принимает не более 500 символов.")
        with self.db.session() as session:
            post = session.get(GeneratedPost, post_id)
            if post is None:
                raise ValueError("Вариант не найден.")
            if post.status in {"published", "publishing"}:
                raise ValueError("Опубликованный пост нельзя редактировать.")
            if post.status == "uncertain":
                raise ValueError(
                    "Текст поста с неподтверждённой публикацией нельзя изменить: "
                    "сначала проверьте результат в Threads."
                )
            publication = session.scalar(
                select(Publication).where(Publication.generated_post_id == post.id)
            )
            if publication is not None and publication.status in {
                "published",
                "publishing",
            }:
                raise ValueError("Опубликованный пост нельзя редактировать.")
            if publication is not None and publication.status == "uncertain":
                raise ValueError(
                    "Текст поста с неподтверждённой публикацией нельзя изменить: "
                    "сначала проверьте результат в Threads."
                )
            post.text = text
            if publication is not None:
                # Keep the publication record in sync for every editable
                # linked publication (scheduled, awaiting, failed, cancelled)
                # so a later reschedule cannot publish stale text.
                publication.text = text
                publication.updated_at = utcnow()
                if publication.status in {"scheduled", "awaiting_approval"}:
                    post.status = publication.status
                elif status:
                    post.status = status
            elif status:
                post.status = status
            post.updated_at = utcnow()
            session.flush()
            session.expunge(post)
            return post

    def set_status(self, post_id: int, status: str) -> None:
        with self.db.session() as session:
            post = session.get(GeneratedPost, post_id)
            if post is None:
                raise ValueError("Вариант не найден.")
            publication = session.scalar(
                select(Publication).where(Publication.generated_post_id == post.id)
            )
            locked_statuses = LOCKED_EDIT_STATUSES
            if (
                post.status in locked_statuses
                or (publication is not None and publication.status in locked_statuses)
            ):
                raise ValueError(
                    "Нельзя изменить статус опубликованного или публикуемого поста."
                )
            post.status = status
            post.updated_at = utcnow()

    def save(self, post_id: int) -> None:
        self.set_status(post_id, "saved")

    def reject(self, post_id: int) -> None:
        with self.db.session() as session:
            post = session.get(GeneratedPost, post_id)
            if post is None:
                raise ValueError("Вариант не найден.")
            publication = session.scalar(
                select(Publication).where(Publication.generated_post_id == post.id)
            )
            if post.status in LOCKED_EDIT_STATUSES or (
                publication is not None
                and publication.status in LOCKED_EDIT_STATUSES
            ):
                # A published/in-progress/uncertain publication must keep the
                # post consistent; rejecting it cannot cancel a remote post.
                return
            if publication is not None and publication.status in {
                "scheduled",
                "awaiting_approval",
            }:
                publication.status = "cancelled"
                publication.last_error = ""
            post.status = "rejected"
            post.updated_at = utcnow()

    def duplicate_as_draft(self, post_id: int) -> GeneratedPost:
        with self.db.session() as session:
            original = session.get(GeneratedPost, post_id)
            if original is None:
                raise ValueError("Вариант не найден.")
            copy = GeneratedPost(
                trend_post_id=original.trend_post_id,
                account_id=original.account_id,
                variant_index=original.variant_index,
                generation_key=f"copy-{uuid.uuid4().hex[:8]}",
                text=original.text,
                angle=original.angle,
                rationale=original.rationale,
                status="draft",
                ai_model=original.ai_model,
                source=original.source,
                originality_score=original.originality_score,
            )
            session.add(copy)
            session.flush()
            session.expunge(copy)
            return copy

    def delete(self, post_id: int) -> None:
        """Delete a draft or rejected idea without touching publications or trends."""
        with self.db.session() as session:
            post = session.get(GeneratedPost, post_id)
            if post is None:
                raise ValueError("Идея не найдена.")
            if post.status not in DELETABLE_STATUSES:
                raise ValueError(
                    "Удалить можно только черновик или отклонённую идею."
                )
            # Detach any linked publication explicitly: the relationship has a
            # delete-orphan cascade, and the publication history must survive.
            session.execute(
                update(Publication)
                .where(Publication.generated_post_id == post.id)
                .values(generated_post_id=None)
            )
            session.execute(
                sql_delete(GeneratedPost).where(GeneratedPost.id == post.id)
            )

    def counts(self) -> dict[str, int]:
        from sqlalchemy import func

        with self.db.session() as session:
            total = session.scalar(select(func.count(GeneratedPost.id))) or 0
            saved = (
                session.scalar(
                    select(func.count(GeneratedPost.id)).where(
                        GeneratedPost.status.in_(["saved", "selected"])
                    )
                )
                or 0
            )
            published = (
                session.scalar(
                    select(func.count(GeneratedPost.id)).where(
                        GeneratedPost.status == "published"
                    )
                )
                or 0
            )
        return {"total": int(total), "saved": int(saved), "published": int(published)}

    def format_for(self, post_id: int) -> str:
        with self.db.session() as session:
            post = session.get(GeneratedPost, post_id)
            return classify_format(post.text) if post else ""
