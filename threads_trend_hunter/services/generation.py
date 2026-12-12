"""Persistence and editing of AI-generated Threads variants."""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select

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
            if publication is not None and publication.status in {
                "scheduled",
                "awaiting_approval",
            }:
                # Keep the queue in sync: editing a scheduled variant must not
                # leave the old text in the publication record.
                publication.text = text
                publication.updated_at = utcnow()
                post.status = publication.status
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
