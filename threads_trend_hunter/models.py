"""SQLAlchemy models for the local Threads Trend Hunter database."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .utils import utcnow


class Base(DeclarativeBase):
    pass


def _now() -> datetime:
    return utcnow()


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    value: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    threads_user_id: Mapped[str | None] = mapped_column(String(64), unique=True, index=True)
    username: Mapped[str] = mapped_column(String(120), default="")
    name: Mapped[str] = mapped_column(String(200), default="")
    biography: Mapped[str] = mapped_column(Text, default="")
    profile_picture_url: Mapped[str] = mapped_column(Text, default="")
    followers_count: Mapped[int | None] = mapped_column(Integer)
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    own_posts: Mapped[list[OwnPost]] = relationship(
        back_populates="account", cascade="all, delete-orphan"
    )
    analyses: Mapped[list[AccountAnalysis]] = relationship(
        back_populates="account", cascade="all, delete-orphan"
    )

    @property
    def display_handle(self) -> str:
        return f"@{self.username}" if self.username else "Аккаунт не подключён"


class OwnPost(Base):
    __tablename__ = "own_posts"
    __table_args__ = (UniqueConstraint("account_id", "external_id", name="uq_own_post_account"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    external_id: Mapped[str] = mapped_column(String(120), index=True)
    text: Mapped[str] = mapped_column(Text, default="")
    permalink: Mapped[str] = mapped_column(Text, default="")
    topic_tag: Mapped[str] = mapped_column(String(160), default="")
    media_type: Mapped[str] = mapped_column(String(80), default="TEXT_POST")
    published_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    likes: Mapped[int | None] = mapped_column(Integer)
    replies: Mapped[int | None] = mapped_column(Integer)
    reposts: Mapped[int | None] = mapped_column(Integer)
    quotes: Mapped[int | None] = mapped_column(Integer)
    views: Mapped[int | None] = mapped_column(Integer)
    shares: Mapped[int | None] = mapped_column(Integer)
    topic: Mapped[str] = mapped_column(String(120), default="")
    format: Mapped[str] = mapped_column(String(120), default="")
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime)
    raw_json: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    account: Mapped[Account] = relationship(back_populates="own_posts")


class TrendPost(Base):
    __tablename__ = "trend_posts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    external_id: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    source: Mapped[str] = mapped_column(String(40), default="threads_api", index=True)
    author_username: Mapped[str] = mapped_column(String(120), default="")
    author_name: Mapped[str] = mapped_column(String(200), default="")
    text: Mapped[str] = mapped_column(Text, default="")
    permalink: Mapped[str] = mapped_column(Text, default="")
    topic_tag: Mapped[str] = mapped_column(String(160), default="")
    topic: Mapped[str] = mapped_column(String(120), default="другое", index=True)
    source_keyword: Mapped[str] = mapped_column(String(200), default="")
    search_type: Mapped[str] = mapped_column(String(20), default="TOP")
    search_rank: Mapped[int | None] = mapped_column(Integer)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, default=_now, index=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime)

    likes: Mapped[int | None] = mapped_column(Integer)
    replies: Mapped[int | None] = mapped_column(Integer)
    reposts: Mapped[int | None] = mapped_column(Integer)
    quotes: Mapped[int | None] = mapped_column(Integer)
    views: Mapped[int | None] = mapped_column(Integer)
    has_metrics: Mapped[bool] = mapped_column(Boolean, default=False)
    metrics_source: Mapped[str] = mapped_column(String(40), default="")

    relevance_score: Mapped[float] = mapped_column(Float, default=0.0)
    virality_score: Mapped[float] = mapped_column(Float, default=0.0)
    trend_score: Mapped[float] = mapped_column(Float, default=0.0, index=True)
    confidence: Mapped[str] = mapped_column(String(20), default="low")
    ai_notes: Mapped[str] = mapped_column(Text, default="")
    is_saved: Mapped[bool] = mapped_column(Boolean, default=False)
    is_hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    raw_json: Mapped[dict | None] = mapped_column(JSON)

    snapshots: Mapped[list[TrendSnapshot]] = relationship(
        back_populates="trend", cascade="all, delete-orphan"
    )
    generated_posts: Mapped[list[GeneratedPost]] = relationship(back_populates="trend")

    @property
    def is_demo(self) -> bool:
        return self.source == "demo"

    @property
    def engagement_total(self) -> int:
        """Weighted actions only (no views), matching the shared formula."""
        from .services.scoring import engagement_actions

        return int(
            round(
                engagement_actions(
                    self.likes, self.replies, self.reposts, self.quotes
                )
            )
        )


class TrendSnapshot(Base):
    __tablename__ = "trend_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trend_post_id: Mapped[int] = mapped_column(
        ForeignKey("trend_posts.id", ondelete="CASCADE"), index=True
    )
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=_now, index=True)
    likes: Mapped[int | None] = mapped_column(Integer)
    replies: Mapped[int | None] = mapped_column(Integer)
    reposts: Mapped[int | None] = mapped_column(Integer)
    views: Mapped[int | None] = mapped_column(Integer)

    trend: Mapped[TrendPost] = relationship(back_populates="snapshots")


class AccountAnalysis(Base):
    __tablename__ = "account_analyses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    topics: Mapped[list] = mapped_column(JSON, default=list)
    audience: Mapped[str] = mapped_column(Text, default="")
    tone: Mapped[str] = mapped_column(Text, default="")
    presentation: Mapped[str] = mapped_column(Text, default="")
    best_topics: Mapped[list] = mapped_column(JSON, default=list)
    best_formats: Mapped[list] = mapped_column(JSON, default=list)
    summary: Mapped[str] = mapped_column(Text, default="")
    style_prompt: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str] = mapped_column(String(120), default="")
    source: Mapped[str] = mapped_column(String(30), default="heuristic")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now, index=True)

    account: Mapped[Account | None] = relationship(back_populates="analyses")


class GeneratedPost(Base):
    __tablename__ = "generated_posts"
    __table_args__ = (
        UniqueConstraint("trend_post_id", "variant_index", "generation_key", name="uq_variant"),
        Index("ix_generated_status", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trend_post_id: Mapped[int | None] = mapped_column(
        ForeignKey("trend_posts.id", ondelete="SET NULL"), index=True
    )
    account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id", ondelete="SET NULL"))
    variant_index: Mapped[int] = mapped_column(Integer, default=1)
    generation_key: Mapped[str] = mapped_column(String(32), default="manual")
    text: Mapped[str] = mapped_column(Text, default="")
    angle: Mapped[str] = mapped_column(String(160), default="")
    rationale: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(30), default="draft", index=True)
    ai_model: Mapped[str] = mapped_column(String(120), default="")
    source: Mapped[str] = mapped_column(String(30), default="ai")
    originality_score: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    trend: Mapped[TrendPost | None] = relationship(back_populates="generated_posts")
    publication: Mapped[Publication | None] = relationship(
        back_populates="generated_post", uselist=False, cascade="all, delete-orphan"
    )


class Publication(Base):
    __tablename__ = "publications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    generated_post_id: Mapped[int | None] = mapped_column(
        ForeignKey("generated_posts.id", ondelete="SET NULL"), unique=True
    )
    account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id", ondelete="SET NULL"))
    text: Mapped[str] = mapped_column(Text, default="")
    topic: Mapped[str] = mapped_column(String(120), default="")
    format: Mapped[str] = mapped_column(String(120), default="")
    status: Mapped[str] = mapped_column(String(30), default="scheduled", index=True)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime)
    external_post_id: Mapped[str | None] = mapped_column(String(160))
    external_permalink: Mapped[str] = mapped_column(Text, default="")
    requires_manual_approval: Mapped[bool] = mapped_column(Boolean, default=True)
    source: Mapped[str] = mapped_column(String(30), default="threads_api")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    generated_post: Mapped[GeneratedPost | None] = relationship(back_populates="publication")

    @property
    def is_demo(self) -> bool:
        return self.source == "demo"


class SyncRun(Base):
    __tablename__ = "sync_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_type: Mapped[str] = mapped_column(String(40), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(30), default="running")
    fetched: Mapped[int] = mapped_column(Integer, default=0)
    inserted: Mapped[int] = mapped_column(Integer, default=0)
    updated: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str] = mapped_column(Text, default="")
