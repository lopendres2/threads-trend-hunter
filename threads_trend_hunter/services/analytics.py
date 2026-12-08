"""Analytics for the dashboard and the Analytics page."""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import func, select

from ..db import Database
from ..models import AccountAnalysis, GeneratedPost, OwnPost, Publication, TrendPost
from ..utils import local_datetime, utcnow
from .scoring import classify_format, classify_topic, engagement_actions
from .settings import SettingsService

log = logging.getLogger("threads_trend_hunter.analytics")


def engagement_of(likes: int | None, replies: int | None, reposts: int | None, quotes: int | None = None) -> int:
    """Backward-compatible integer wrapper around the shared action weights."""
    return int(round(engagement_actions(likes, replies, reposts, quotes)))


def _rate_block(posts: list[OwnPost]) -> dict:
    """ER over posts with known positive views, plus explicit coverage/cap."""
    total = len(posts)
    measured = [post for post in posts if (post.views or 0) > 0]
    measured_views = sum(post.views or 0 for post in measured)
    measured_engagement = sum(
        engagement_actions(post.likes, post.replies, post.reposts, post.quotes)
        for post in measured
    )
    raw_rate = measured_engagement / measured_views * 100 if measured_views else 0.0
    return {
        "engagement_rate": round(min(raw_rate, 100.0), 2),
        "engagement_rate_raw": round(raw_rate, 2),
        "engagement_rate_capped": raw_rate > 100.0,
        "views_coverage": round(len(measured) / total, 3) if total else 0.0,
    }


class AnalyticsService:
    def __init__(self, db: Database, settings: SettingsService, accounts, trends, generation, publishing) -> None:
        self.db = db
        self.settings = settings
        self.accounts = accounts
        self.trends = trends
        self.generation = generation
        self.publishing = publishing

    # ------------------------------------------------------------- dashboard
    def dashboard(self) -> dict:
        account = self.accounts.active_account()
        demo_mode = self.settings.get_bool("demo_mode", True)
        trend_counts = self.trends.counts(
            period_hours=24 * 30, include_demo=demo_mode
        )
        gen_counts = self.generation.counts()
        pub_counts = self.publishing.counts()
        analysis = self.accounts.latest_analysis(account.id if account else None)
        with self.db.session() as session:
            own_stmt = select(func.count(OwnPost.id))
            if account is not None:
                own_stmt = own_stmt.where(OwnPost.account_id == account.id)
            own_count = session.scalar(own_stmt) or 0
            upcoming = list(
                session.scalars(
                    select(Publication)
                    .where(Publication.status.in_(["scheduled", "awaiting_approval"]))
                    .order_by(Publication.scheduled_at)
                    .limit(5)
                ).all()
            )
            recent = list(
                session.scalars(
                    select(Publication)
                    .where(Publication.status == "published")
                    .order_by(Publication.published_at.desc())
                    .limit(5)
                ).all()
            )
            top_stmt = select(TrendPost).where(TrendPost.is_hidden.is_(False))
            if not demo_mode:
                top_stmt = top_stmt.where(TrendPost.source != "demo")
            top = list(
                session.scalars(
                    top_stmt.order_by(TrendPost.trend_score.desc()).limit(4)
                ).all()
            )
        return {
            "account": account,
            "followers": account.followers_count if account else None,
            "own_posts": int(own_count),
            "trends": trend_counts,
            "ideas": gen_counts,
            "publications": pub_counts,
            "scheduled": pub_counts.get("scheduled", 0) + pub_counts.get("awaiting_approval", 0),
            "analysis": analysis,
            "upcoming": upcoming,
            "recent": recent,
            "top": top,
            "demo_mode": self.settings.get_bool("demo_mode", True),
            "last_trend_sync": self.settings.get("last_trend_sync", ""),
            "last_account_sync": self.settings.get("last_account_sync", ""),
        }

    # -------------------------------------------------------------- overview
    def overview(self, days: int = 30) -> dict:
        since = utcnow() - timedelta(days=max(1, days))
        previous_since = since - timedelta(days=max(1, days))
        account = self.accounts.active_account()
        account_filter = [OwnPost.account_id == account.id] if account is not None else []
        with self.db.session() as session:
            posts = list(
                session.scalars(
                    select(OwnPost)
                    .where(OwnPost.published_at >= since, *account_filter)
                    .order_by(OwnPost.published_at.desc())
                ).all()
            )
            previous_posts = list(
                session.scalars(
                    select(OwnPost)
                    .where(
                        OwnPost.published_at >= previous_since,
                        OwnPost.published_at < since,
                        *account_filter,
                    )
                ).all()
            )
            publications = list(
                session.scalars(
                    select(Publication)
                    .where(
                        Publication.status == "published",
                        Publication.published_at >= since,
                        *(
                            [Publication.account_id == account.id]
                            if account is not None
                            else []
                        ),
                    )
                    .order_by(Publication.published_at.desc())
                ).all()
            )
            trend_count = session.scalar(
                select(func.count(TrendPost.id)).where(TrendPost.collected_at >= since)
            ) or 0

        current = self._aggregate(posts)
        previous = self._aggregate(previous_posts)
        by_topic = self._group(posts, key="topic")
        by_format = self._group(posts, key="format")
        best_time = self._best_time(posts)
        top_posts = sorted(
            posts,
            key=lambda p: engagement_of(p.likes, p.replies, p.reposts, p.quotes),
            reverse=True,
        )[:10]
        return {
            "days": days,
            "account": account,
            "summary": current,
            "previous": previous,
            "delta": {
                key: _delta(current.get(key, 0), previous.get(key, 0))
                for key in ("views", "likes", "replies", "reposts", "engagement", "posts")
            },
            "by_topic": by_topic,
            "by_format": by_format,
            "best_time": best_time,
            "top_posts": top_posts,
            "publications": publications,
            "new_trends": int(trend_count),
            "demo_mode": self.settings.get_bool("demo_mode", True),
        }

    def _aggregate(self, posts: list[OwnPost]) -> dict:
        views = sum(post.views or 0 for post in posts)
        likes = sum(post.likes or 0 for post in posts)
        replies = sum(post.replies or 0 for post in posts)
        reposts = sum(post.reposts or 0 for post in posts)
        quotes = sum(post.quotes or 0 for post in posts)
        engagement = int(
            round(
                sum(
                    engagement_actions(
                        post.likes, post.replies, post.reposts, post.quotes
                    )
                    for post in posts
                )
            )
        )
        result = {
            "posts": len(posts),
            "views": views,
            "likes": likes,
            "replies": replies,
            "reposts": reposts,
            "quotes": quotes,
            "engagement": engagement,
            "avg_engagement": round(engagement / len(posts), 1) if posts else 0,
        }
        result.update(_rate_block(posts))
        return result

    def _group(self, posts: list[OwnPost], *, key: str) -> list[dict]:
        buckets: dict[str, list[OwnPost]] = defaultdict(list)
        for post in posts:
            label = getattr(post, key, "") or (
                classify_topic(post.text) if key == "topic" else classify_format(post.text)
            )
            buckets[label].append(post)
        result = []
        for label, items in buckets.items():
            total_eng = int(
                round(
                    sum(
                        engagement_actions(p.likes, p.replies, p.reposts, p.quotes)
                        for p in items
                    )
                )
            )
            total_views = sum(p.views or 0 for p in items)
            row = {
                "label": label,
                "count": len(items),
                "engagement": total_eng,
                "avg_engagement": round(total_eng / len(items), 1) if items else 0,
                "views": total_views,
            }
            row.update(_rate_block(items))
            result.append(row)
        return sorted(result, key=lambda row: row["avg_engagement"], reverse=True)

    def _best_time(self, posts: list[OwnPost]) -> dict:
        buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
        for post in posts:
            dt = local_datetime(post.published_at)
            if dt is None:
                continue
            buckets[(dt.weekday(), dt.hour)].append(
                engagement_of(post.likes, post.replies, post.reposts, post.quotes)
            )
        if not buckets:
            return {}
        (weekday, hour), values = max(
            buckets.items(), key=lambda item: sum(item[1]) / max(len(item[1]), 1)
        )
        weekdays = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
        return {
            "weekday": weekdays[weekday],
            "hour": hour,
            "avg_engagement": round(sum(values) / len(values), 1),
            "sample": len(values),
        }

    # ---------------------------------------------------------------- helpers
    def export_rows(self, days: int = 30) -> list[dict]:
        overview = self.overview(days)
        rows = []
        for post in overview["top_posts"]:
            rows.append(
                {
                    "date": post.published_at.isoformat() if post.published_at else "",
                    "text": post.text,
                    "topic": post.topic,
                    "format": post.format,
                    "views": post.views,
                    "likes": post.likes,
                    "replies": post.replies,
                    "reposts": post.reposts,
                }
            )
        return rows


def _delta(current: float, previous: float) -> float | None:
    if not previous:
        return None
    return round((current - previous) / previous * 100, 1)
