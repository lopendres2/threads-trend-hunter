"""Analytics for the dashboard and the Analytics page."""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from datetime import timedelta

from sqlalchemy import and_, func, select

from ..db import Database
from ..models import AccountAnalysis, GeneratedPost, OwnPost, Publication, TrendPost
from ..utils import local_datetime, utcnow
from .scoring import (
    TOPIC_LABELS,
    classify_format,
    classify_topic,
    engagement_actions,
)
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
        demo_mode = self.settings.get_bool("demo_mode", True)
        account_filter = [OwnPost.account_id == account.id] if account is not None else []
        trend_filters = [TrendPost.collected_at >= since]
        if not demo_mode:
            trend_filters.append(TrendPost.source != "demo")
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
                select(func.count(TrendPost.id)).where(*trend_filters)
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
            "demo_mode": demo_mode,
        }

    # -------------------------------------------------- trend effectiveness
    def trend_effectiveness(self, days: int = 30, *, limit: int = 10) -> dict:
        """Show which discovered trends led to generated ideas and publications.

        The funnel reuses the existing links:
        ``TrendPost -> GeneratedPost -> Publication``.  Publication metrics are
        taken only from the matching ``OwnPost`` of the same account
        (``Publication.external_post_id == OwnPost.external_id``).  A
        publication is counted once even when its metrics are available.
        """
        period_days = max(1, int(days))
        since = utcnow() - timedelta(days=period_days)
        account = self.accounts.active_account()
        demo_mode = self.settings.get_bool("demo_mode", True)
        account_id = account.id if account is not None else None

        trend_filters = [TrendPost.collected_at >= since]
        if not demo_mode:
            trend_filters.append(TrendPost.source != "demo")
        idea_filters = [GeneratedPost.created_at >= since]
        publication_filters = [
            Publication.status == "published",
            Publication.published_at >= since,
        ]
        if account_id is not None:
            idea_filters.append(GeneratedPost.account_id == account_id)
            publication_filters.append(Publication.account_id == account_id)
        if not demo_mode:
            publication_filters.append(Publication.source != "demo")

        own_join = and_(
            OwnPost.account_id == Publication.account_id,
            OwnPost.external_id == Publication.external_post_id,
            Publication.external_post_id.is_not(None),
            Publication.external_post_id != "",
        )

        with self.db.session() as session:
            trend_rows = list(
                session.execute(
                    select(TrendPost.id, TrendPost.source).where(*trend_filters)
                ).all()
            )
            idea_rows = list(
                session.execute(
                    select(GeneratedPost.id, GeneratedPost.trend_post_id).where(
                        *idea_filters
                    )
                ).all()
            )
            publication_rows = list(
                session.execute(
                    select(Publication, GeneratedPost, TrendPost, OwnPost)
                    .outerjoin(
                        GeneratedPost,
                        Publication.generated_post_id == GeneratedPost.id,
                    )
                    .outerjoin(
                        TrendPost,
                        GeneratedPost.trend_post_id == TrendPost.id,
                    )
                    .outerjoin(OwnPost, own_join)
                    .where(*publication_filters)
                    .order_by(Publication.published_at.desc(), Publication.id.desc())
                ).all()
            )

        trend_ids = {int(trend_id) for trend_id, _source in trend_rows}
        demo_trends = sum(
            1 for _trend_id, source in trend_rows if source == "demo"
        )
        idea_ids = {int(idea_id) for idea_id, _trend_id in idea_rows}
        ideas_per_trend = Counter(
            int(trend_id)
            for _idea_id, trend_id in idea_rows
            if trend_id is not None
        )

        records = []
        for publication, generated, trend, own in publication_rows:
            text = publication.text or (
                generated.text if generated is not None else ""
            )
            topic = (publication.topic or "").strip() or classify_topic(text)
            post_format = (publication.format or "").strip() or classify_format(text)
            trend_meta = None
            if trend is not None:
                trend_topic = (trend.topic or "").strip() or classify_topic(
                    trend.text, trend.topic_tag
                )
                trend_meta = {
                    "trend_id": int(trend.id),
                    "text": trend.text or "",
                    "author_username": trend.author_username or "",
                    "permalink": trend.permalink or "",
                    "topic": trend_topic,
                    "source_keyword": trend.source_keyword or "",
                    "source": trend.source or "",
                    "is_demo": trend.is_demo,
                    "trend_score": float(trend.trend_score or 0.0),
                    "collected_at": trend.collected_at,
                }
            records.append(
                {
                    "publication_id": int(publication.id),
                    "idea_id": int(generated.id) if generated is not None else None,
                    "trend_id": int(trend.id) if trend is not None else None,
                    "trend": trend_meta,
                    "topic": topic,
                    "format": post_format,
                    "published_at": publication.published_at,
                    "source": publication.source or "",
                    "is_demo": publication.source == "demo"
                    or bool(trend_meta and trend_meta["is_demo"]),
                    "metrics": _metrics_from_own(own),
                }
            )

        metric_totals = _metric_totals(records)
        trends_with_ideas = {
            int(trend_id)
            for _idea_id, trend_id in idea_rows
            if trend_id is not None and int(trend_id) in trend_ids
        }
        trends_with_publications = {
            record["trend_id"]
            for record in records
            if record["trend_id"] is not None
            and record["trend_id"] in trend_ids
        }
        ideas_with_publications = {
            record["idea_id"]
            for record in records
            if record["idea_id"] is not None and record["idea_id"] in idea_ids
        }
        unlinked_publications = sum(
            1 for record in records if record["trend_id"] is None
        )

        summary = {
            "trends_found": len(trend_ids),
            "ideas_generated": len(idea_ids),
            "posts_published": len(records),
            "unlinked_publications": unlinked_publications,
            "demo_trends": demo_trends,
            "demo_publications": sum(
                1 for record in records if record["is_demo"]
            ),
        }
        summary.update(metric_totals)

        conversion = {
            "trends_with_ideas": len(trends_with_ideas),
            "trends_with_publications": len(trends_with_publications),
            "ideas_with_publications": len(ideas_with_publications),
            "trend_to_idea": _percent(
                len(trends_with_ideas), len(trend_ids)
            ),
            "idea_to_publication": _percent(
                len(ideas_with_publications), len(idea_ids)
            ),
            "trend_to_publication": _percent(
                len(trends_with_publications), len(trend_ids)
            ),
        }

        trend_buckets: dict[int, list[dict]] = defaultdict(list)
        trend_meta_by_id: dict[int, dict] = {}
        for record in records:
            if record["trend_id"] is None or record["trend"] is None:
                continue
            trend_buckets[record["trend_id"]].append(record)
            trend_meta_by_id[record["trend_id"]] = record["trend"]

        top_trends = []
        for trend_id, items in trend_buckets.items():
            meta = trend_meta_by_id[trend_id]
            row = {
                "trend_id": trend_id,
                "text": meta["text"],
                "author_username": meta["author_username"],
                "permalink": meta["permalink"],
                "topic": meta["topic"],
                "topic_label": TOPIC_LABELS.get(
                    meta["topic"], meta["topic"]
                ),
                "source_keyword": meta["source_keyword"],
                "source": meta["source"],
                "is_demo": meta["is_demo"],
                "trend_score": meta["trend_score"],
                "collected_at": meta["collected_at"],
                "ideas": int(ideas_per_trend.get(trend_id, 0)),
                "publications": len(items),
                "last_published_at": max(
                    (
                        item["published_at"]
                        for item in items
                        if item["published_at"] is not None
                    ),
                    default=None,
                ),
            }
            row.update(_metric_totals(items))
            top_trends.append(row)
        top_trends.sort(key=_trend_result_sort_key, reverse=True)
        max_trends = max(1, min(int(limit), 50))
        top_trends = top_trends[:max_trends]

        topics = _group_results(records, "topic")
        formats = _group_results(records, "format")
        has_demo_data = demo_trends > 0 or any(
            record["is_demo"] for record in records
        )
        return {
            "days": period_days,
            "account": account,
            "demo_mode": demo_mode,
            "has_demo_data": has_demo_data,
            "summary": summary,
            "conversion": conversion,
            "top_trends": top_trends,
            "topics": topics,
            "formats": formats,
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


_TREND_METRIC_KEYS = (
    "views",
    "likes",
    "replies",
    "reposts",
    "quotes",
    "interactions",
)


def _metrics_from_own(own: OwnPost | None) -> dict:
    """Return publication metrics without turning unknown values into zero."""
    if own is None:
        result = {key: None for key in _TREND_METRIC_KEYS}
        result.update(
            {
                "has_metrics": False,
                "has_views": False,
                "has_interactions": False,
            }
        )
        return result
    action_values = (own.likes, own.replies, own.reposts, own.quotes)
    has_interactions = any(value is not None for value in action_values)
    interactions = (
        int(round(engagement_actions(*action_values)))
        if has_interactions
        else None
    )
    result = {
        "views": own.views,
        "likes": own.likes,
        "replies": own.replies,
        "reposts": own.reposts,
        "quotes": own.quotes,
        "interactions": interactions,
    }
    result["has_views"] = result["views"] is not None
    result["has_interactions"] = result["interactions"] is not None
    result["has_metrics"] = any(
        result[key] is not None for key in _TREND_METRIC_KEYS
    )
    return result


def _metric_totals(records: list[dict]) -> dict:
    metrics = [record["metrics"] for record in records]
    totals: dict = {}
    for key in _TREND_METRIC_KEYS:
        known = [item[key] for item in metrics if item[key] is not None]
        totals[key] = sum(known) if known else None
    views_posts = sum(1 for item in metrics if item["has_views"])
    interactions_posts = sum(
        1 for item in metrics if item["has_interactions"]
    )
    posts_with_metrics = sum(1 for item in metrics if item["has_metrics"])
    totals.update(
        {
            "posts_with_metrics": posts_with_metrics,
            "posts_without_metrics": len(records) - posts_with_metrics,
            "views_posts": views_posts,
            "interactions_posts": interactions_posts,
            "avg_views": (
                round(totals["views"] / views_posts, 1)
                if totals["views"] is not None and views_posts
                else None
            ),
            "avg_interactions": (
                round(totals["interactions"] / interactions_posts, 1)
                if totals["interactions"] is not None
                and interactions_posts
                else None
            ),
        }
    )
    return totals


def _group_results(records: list[dict], key: str) -> list[dict]:
    buckets: dict[str, list[dict]] = defaultdict(list)
    for record in records:
        buckets[record[key]].append(record)
    rows = []
    for label, items in buckets.items():
        row = {"label": label, "publications": len(items)}
        row.update(_metric_totals(items))
        rows.append(row)
    rows.sort(key=_group_result_sort_key, reverse=True)
    return rows


def _result_rank(row: dict) -> tuple:
    interactions = row.get("interactions")
    avg_interactions = row.get("avg_interactions")
    views = row.get("views")
    return (
        1 if interactions is not None else 0,
        interactions if interactions is not None else -1,
        avg_interactions if avg_interactions is not None else -1,
        row.get("publications", 0),
        views if views is not None else -1,
    )


def _group_result_sort_key(row: dict) -> tuple:
    return (*_result_rank(row), str(row.get("label", "")))


def _trend_result_sort_key(row: dict) -> tuple:
    return (
        *_result_rank(row),
        float(row.get("trend_score") or 0.0),
        int(row.get("trend_id") or 0),
    )


def _percent(numerator: int, denominator: int) -> float | None:
    if not denominator:
        return None
    return round(numerator / denominator * 100, 1)
