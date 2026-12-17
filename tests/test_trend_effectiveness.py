from __future__ import annotations

import tempfile
import unittest
import uuid
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from threads_trend_hunter.context import create_context
from threads_trend_hunter.models import (
    Account,
    GeneratedPost,
    OwnPost,
    Publication,
    TrendPost,
)
from threads_trend_hunter.utils import utcnow


class TrendEffectivenessFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.settings.set("demo_mode", False)
        self._variant = 0

    def tearDown(self) -> None:
        self.context.shutdown()
        self.tmp.cleanup()

    def _account(self, user_id: str, *, active: bool = True) -> int:
        with self.context.db.session() as session:
            account = Account(
                threads_user_id=user_id,
                username=user_id,
                name=user_id,
                is_active=active,
            )
            session.add(account)
            session.flush()
            return account.id

    def _activate_only(self, account_id: int) -> None:
        with self.context.db.session() as session:
            for account in session.scalars(select(Account)).all():
                account.is_active = account.id == account_id

    def _trend(
        self,
        text: str = "Исходный тренд",
        *,
        topic: str = "вязание",
        source: str = "threads_api",
        age_days: float = 0,
    ) -> int:
        with self.context.db.session() as session:
            trend = TrendPost(
                external_id=f"trend-{uuid.uuid4().hex}",
                source=source,
                text=text,
                topic=topic,
                collected_at=utcnow() - timedelta(days=age_days),
                published_at=utcnow() - timedelta(days=age_days),
            )
            session.add(trend)
            session.flush()
            return trend.id

    def _idea(
        self,
        trend_id: int | None,
        account_id: int | None,
        *,
        age_days: float = 0,
        status: str = "saved",
    ) -> int:
        self._variant += 1
        with self.context.db.session() as session:
            idea = GeneratedPost(
                trend_post_id=trend_id,
                account_id=account_id,
                variant_index=self._variant,
                generation_key=uuid.uuid4().hex[:8],
                text=f"Идея {self._variant}",
                status=status,
                source="heuristic",
                created_at=utcnow() - timedelta(days=age_days),
                updated_at=utcnow() - timedelta(days=age_days),
            )
            session.add(idea)
            session.flush()
            return idea.id

    def _publication(
        self,
        idea_id: int,
        account_id: int,
        *,
        external_id: str,
        age_days: float = 0,
        source: str = "threads_api",
        status: str = "published",
        topic: str = "вязание",
        post_format: str = "польза",
    ) -> int:
        with self.context.db.session() as session:
            publication = Publication(
                generated_post_id=idea_id,
                account_id=account_id,
                text="Опубликованный пост",
                topic=topic,
                format=post_format,
                status=status,
                published_at=(
                    utcnow() - timedelta(days=age_days)
                    if status == "published"
                    else None
                ),
                external_post_id=external_id,
                external_permalink=f"https://www.threads.com/post/{external_id}",
                source=source,
            )
            session.add(publication)
            session.flush()
            return publication.id

    def _own_post(
        self,
        account_id: int,
        external_id: str,
        *,
        views: int | None = None,
        likes: int | None = None,
        replies: int | None = None,
        reposts: int | None = None,
        quotes: int | None = None,
    ) -> None:
        with self.context.db.session() as session:
            session.add(
                OwnPost(
                    account_id=account_id,
                    external_id=external_id,
                    text="Опубликованный пост",
                    published_at=utcnow(),
                    views=views,
                    likes=likes,
                    replies=replies,
                    reposts=reposts,
                    quotes=quotes,
                )
            )


class TrendEffectivenessServiceTests(TrendEffectivenessFixture):
    def test_trend_idea_publication_linkage_and_conversion(self):
        account_id = self._account("account-a")
        knit_trend = self._trend("Вязаная сумка", topic="вязание")
        bag_trend = self._trend("Сумка на заказ", topic="сумки")
        published_idea = self._idea(knit_trend, account_id, status="published")
        self._idea(knit_trend, account_id)
        second_idea = self._idea(bag_trend, account_id, status="published")
        self._publication(
            published_idea,
            account_id,
            external_id="own-linked",
            topic="вязание",
            post_format="польза",
        )
        self._publication(
            second_idea,
            account_id,
            external_id="own-without-metrics",
            topic="сумки",
            post_format="вопрос",
        )
        self._own_post(
            account_id,
            "own-linked",
            views=1000,
            likes=10,
            replies=2,
            reposts=1,
            quotes=0,
        )

        data = self.context.analytics.trend_effectiveness(30)
        summary = data["summary"]
        conversion = data["conversion"]

        self.assertEqual(summary["trends_found"], 2)
        self.assertEqual(summary["ideas_generated"], 3)
        self.assertEqual(summary["posts_published"], 2)
        self.assertEqual(summary["views"], 1000)
        self.assertEqual(summary["likes"], 10)
        self.assertEqual(summary["replies"], 2)
        self.assertEqual(summary["reposts"], 1)
        self.assertEqual(summary["quotes"], 0)
        self.assertEqual(summary["interactions"], 17)
        self.assertEqual(summary["posts_with_metrics"], 1)
        self.assertEqual(summary["posts_without_metrics"], 1)
        self.assertEqual(summary["views_posts"], 1)
        self.assertEqual(summary["interactions_posts"], 1)

        self.assertEqual(conversion["trends_with_ideas"], 2)
        self.assertEqual(conversion["trends_with_publications"], 2)
        self.assertEqual(conversion["ideas_with_publications"], 2)
        self.assertEqual(conversion["trend_to_idea"], 100.0)
        self.assertEqual(conversion["idea_to_publication"], 66.7)
        self.assertEqual(conversion["trend_to_publication"], 100.0)

        top = data["top_trends"]
        self.assertEqual(len(top), 2)
        self.assertEqual(top[0]["trend_id"], knit_trend)
        self.assertEqual(top[0]["ideas"], 2)
        self.assertEqual(top[0]["publications"], 1)
        self.assertEqual(top[0]["views"], 1000)
        self.assertEqual(top[0]["interactions"], 17)
        self.assertEqual(top[1]["trend_id"], bag_trend)
        self.assertIsNone(top[1]["views"])
        self.assertIsNone(top[1]["interactions"])

        topics = {row["label"]: row for row in data["topics"]}
        self.assertEqual(topics["вязание"]["publications"], 1)
        self.assertEqual(topics["вязание"]["avg_interactions"], 17.0)
        self.assertEqual(topics["сумки"]["publications"], 1)
        self.assertIsNone(topics["сумки"]["interactions"])
        formats = {row["label"]: row for row in data["formats"]}
        self.assertEqual(formats["польза"]["interactions"], 17)
        self.assertIsNone(formats["вопрос"]["interactions"])

    def test_missing_metrics_are_none_and_known_zero_is_zero(self):
        account_id = self._account("account-zero")
        trend_id = self._trend()
        idea_id = self._idea(trend_id, account_id, status="published")
        self._publication(idea_id, account_id, external_id="ext-missing")

        data = self.context.analytics.trend_effectiveness(30)
        summary = data["summary"]
        self.assertEqual(summary["posts_published"], 1)
        self.assertEqual(summary["posts_with_metrics"], 0)
        self.assertEqual(summary["posts_without_metrics"], 1)
        self.assertIsNone(summary["views"])
        self.assertIsNone(summary["likes"])
        self.assertIsNone(summary["replies"])
        self.assertIsNone(summary["reposts"])
        self.assertIsNone(summary["quotes"])
        self.assertIsNone(summary["interactions"])
        self.assertIsNone(summary["avg_views"])
        self.assertIsNone(summary["avg_interactions"])
        self.assertIsNone(data["top_trends"][0]["views"])
        self.assertIsNone(data["top_trends"][0]["interactions"])
        self.assertIsNone(data["topics"][0]["avg_interactions"])

        self._own_post(
            account_id,
            "ext-missing",
            views=0,
            likes=0,
            replies=0,
            reposts=0,
            quotes=0,
        )
        known_zero = self.context.analytics.trend_effectiveness(30)
        zero_summary = known_zero["summary"]
        self.assertEqual(zero_summary["views"], 0)
        self.assertEqual(zero_summary["interactions"], 0)
        self.assertEqual(zero_summary["posts_with_metrics"], 1)
        self.assertEqual(zero_summary["views_posts"], 1)
        self.assertEqual(zero_summary["interactions_posts"], 1)
        self.assertEqual(zero_summary["avg_views"], 0.0)
        self.assertEqual(zero_summary["avg_interactions"], 0.0)

    def test_missing_metrics_do_not_contribute_zero_to_partial_totals(self):
        account_id = self._account("account-partial")
        trend_id = self._trend()
        first_idea = self._idea(trend_id, account_id, status="published")
        second_idea = self._idea(trend_id, account_id, status="published")
        self._publication(first_idea, account_id, external_id="known")
        self._publication(second_idea, account_id, external_id="unknown")
        self._own_post(
            account_id,
            "known",
            views=500,
            likes=5,
            replies=0,
            reposts=0,
            quotes=0,
        )

        data = self.context.analytics.trend_effectiveness(30)
        summary = data["summary"]
        self.assertEqual(summary["posts_published"], 2)
        self.assertEqual(summary["views"], 500)
        self.assertEqual(summary["interactions"], 5)
        self.assertEqual(summary["posts_with_metrics"], 1)
        self.assertEqual(summary["posts_without_metrics"], 1)
        self.assertEqual(summary["views_posts"], 1)
        self.assertEqual(summary["interactions_posts"], 1)

    def test_account_separation_and_metrics_match_by_account(self):
        account_a = self._account("account-a")
        account_b = self._account("account-b", active=False)
        trend_a = self._trend("Тренд A", topic="вязание")
        trend_b = self._trend("Тренд B", topic="сумки")
        idea_a = self._idea(trend_a, account_a, status="published")
        idea_b = self._idea(trend_b, account_b, status="published")
        self._publication(
            idea_a,
            account_a,
            external_id="shared-external",
            topic="вязание",
        )
        self._publication(
            idea_b,
            account_b,
            external_id="shared-external",
            topic="сумки",
        )
        self._own_post(
            account_a,
            "shared-external",
            views=1000,
            likes=100,
            replies=0,
            reposts=0,
            quotes=0,
        )
        self._own_post(
            account_b,
            "shared-external",
            views=9000,
            likes=900,
            replies=0,
            reposts=0,
            quotes=0,
        )

        self._activate_only(account_a)
        data_a = self.context.analytics.trend_effectiveness(30)
        self.assertEqual(data_a["summary"]["ideas_generated"], 1)
        self.assertEqual(data_a["summary"]["posts_published"], 1)
        self.assertEqual(data_a["summary"]["views"], 1000)
        self.assertEqual(data_a["summary"]["interactions"], 100)
        self.assertEqual([row["trend_id"] for row in data_a["top_trends"]], [trend_a])
        self.assertEqual([row["label"] for row in data_a["topics"]], ["вязание"])

        self._activate_only(account_b)
        data_b = self.context.analytics.trend_effectiveness(30)
        self.assertEqual(data_b["summary"]["ideas_generated"], 1)
        self.assertEqual(data_b["summary"]["posts_published"], 1)
        self.assertEqual(data_b["summary"]["views"], 9000)
        self.assertEqual(data_b["summary"]["interactions"], 900)
        self.assertEqual([row["trend_id"] for row in data_b["top_trends"]], [trend_b])
        self.assertEqual([row["label"] for row in data_b["topics"]], ["сумки"])

    def test_period_filter_applies_to_trends_ideas_and_publications(self):
        account_id = self._account("account-period")
        old_trend = self._trend("Старый тренд", topic="вязание", age_days=60)
        old_idea = self._idea(old_trend, account_id, age_days=60, status="published")
        self._publication(
            old_idea,
            account_id,
            external_id="old-ext",
            age_days=60,
            topic="вязание",
        )
        self._own_post(account_id, "old-ext", views=100, likes=10)

        new_trend = self._trend("Новый тренд", topic="сумки", age_days=1)
        new_idea = self._idea(new_trend, account_id, age_days=1, status="published")
        self._publication(
            new_idea,
            account_id,
            external_id="new-ext",
            age_days=1,
            topic="сумки",
        )
        self._own_post(account_id, "new-ext", views=200, likes=20)

        month = self.context.analytics.trend_effectiveness(30)
        self.assertEqual(month["summary"]["trends_found"], 1)
        self.assertEqual(month["summary"]["ideas_generated"], 1)
        self.assertEqual(month["summary"]["posts_published"], 1)
        self.assertEqual(month["summary"]["views"], 200)
        self.assertEqual(month["summary"]["interactions"], 20)
        self.assertEqual(
            [row["trend_id"] for row in month["top_trends"]], [new_trend]
        )

        quarter = self.context.analytics.trend_effectiveness(90)
        self.assertEqual(quarter["summary"]["trends_found"], 2)
        self.assertEqual(quarter["summary"]["ideas_generated"], 2)
        self.assertEqual(quarter["summary"]["posts_published"], 2)
        self.assertEqual(quarter["summary"]["views"], 300)
        self.assertEqual(quarter["summary"]["interactions"], 30)
        self.assertEqual(
            {row["trend_id"] for row in quarter["top_trends"]},
            {old_trend, new_trend},
        )

    def test_publication_is_counted_once_with_metrics_and_without_double_counting(self):
        account_id = self._account("account-single")
        trend_id = self._trend()
        idea_id = self._idea(trend_id, account_id, status="published")
        self._publication(idea_id, account_id, external_id="single-ext")
        self._own_post(account_id, "single-ext", views=300, likes=30)

        data = self.context.analytics.trend_effectiveness(30)
        self.assertEqual(data["summary"]["posts_published"], 1)
        self.assertEqual(data["summary"]["views"], 300)
        self.assertEqual(data["summary"]["interactions"], 30)
        self.assertEqual(data["conversion"]["ideas_with_publications"], 1)
        self.assertEqual(data["top_trends"][0]["publications"], 1)
        self.assertEqual(data["top_trends"][0]["ideas"], 1)
        self.assertEqual(data["topics"][0]["publications"], 1)
        self.assertEqual(data["formats"][0]["publications"], 1)

    def test_empty_data_returns_zero_counts_and_unknown_metrics(self):
        data = self.context.analytics.trend_effectiveness(30)
        summary = data["summary"]
        conversion = data["conversion"]
        self.assertEqual(summary["trends_found"], 0)
        self.assertEqual(summary["ideas_generated"], 0)
        self.assertEqual(summary["posts_published"], 0)
        self.assertIsNone(summary["views"])
        self.assertIsNone(summary["interactions"])
        self.assertIsNone(conversion["trend_to_idea"])
        self.assertIsNone(conversion["idea_to_publication"])
        self.assertIsNone(conversion["trend_to_publication"])
        self.assertEqual(data["top_trends"], [])
        self.assertEqual(data["topics"], [])
        self.assertEqual(data["formats"], [])
        self.assertFalse(data["demo_mode"])
        self.assertFalse(data["has_demo_data"])
        self.assertIsNone(data["account"])

    def test_real_mode_excludes_demo_rows(self):
        account_id = self._account("real-account")
        demo_trend = self._trend("Демо-тренд", source="demo")
        real_trend = self._trend("Реальный тренд", source="threads_api")
        demo_idea = self._idea(demo_trend, account_id, status="published")
        real_idea = self._idea(real_trend, account_id, status="published")
        self._publication(
            demo_idea,
            account_id,
            external_id="demo-ext",
            source="demo",
        )
        self._publication(
            real_idea,
            account_id,
            external_id="real-ext",
            source="threads_api",
        )
        self._own_post(account_id, "demo-ext", views=10, likes=1)
        self._own_post(account_id, "real-ext", views=20, likes=2)

        data = self.context.analytics.trend_effectiveness(30)
        self.assertEqual(data["summary"]["trends_found"], 1)
        self.assertEqual(data["summary"]["ideas_generated"], 2)
        self.assertEqual(data["summary"]["posts_published"], 1)
        self.assertEqual(data["summary"]["views"], 20)
        self.assertEqual(data["summary"]["interactions"], 2)
        self.assertEqual([row["trend_id"] for row in data["top_trends"]], [real_trend])
        self.assertFalse(data["has_demo_data"])


class DemoTrendEffectivenessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()

    def tearDown(self) -> None:
        self.context.shutdown()
        self.tmp.cleanup()

    def test_demo_publish_is_marked_and_counted_once_without_metrics(self):
        trend = self.context.trends.top_trends(1)[0]
        idea = self.context.generation.generate(trend.id, count=1)[0]
        publication = self.context.publishing.publish_now(idea.id)
        self.assertEqual(publication.status, "published")

        data = self.context.analytics.trend_effectiveness(30)
        summary = data["summary"]
        self.assertTrue(data["demo_mode"])
        self.assertTrue(data["has_demo_data"])
        self.assertEqual(summary["trends_found"], 15)
        self.assertEqual(summary["demo_trends"], 15)
        self.assertEqual(summary["ideas_generated"], 1)
        self.assertEqual(summary["posts_published"], 1)
        self.assertEqual(summary["demo_publications"], 1)
        self.assertEqual(summary["posts_with_metrics"], 0)
        self.assertEqual(summary["posts_without_metrics"], 1)
        self.assertIsNone(summary["views"])
        self.assertIsNone(summary["interactions"])

        self.assertEqual(len(data["top_trends"]), 1)
        top = data["top_trends"][0]
        self.assertEqual(top["trend_id"], trend.id)
        self.assertTrue(top["is_demo"])
        self.assertEqual(top["publications"], 1)
        self.assertIsNone(top["views"])
        self.assertIsNone(top["interactions"])
        self.assertEqual(data["topics"][0]["publications"], 1)
        self.assertEqual(data["formats"][0]["publications"], 1)


if __name__ == "__main__":
    unittest.main()
