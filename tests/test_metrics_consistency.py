from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import func, select

from threads_trend_hunter.context import create_context
from threads_trend_hunter.integrations.demo import demo_trend_items
from threads_trend_hunter.models import TrendPost, TrendSnapshot
from threads_trend_hunter.services.analytics import AnalyticsService, _rate_block, engagement_of
from threads_trend_hunter.services.scoring import (
    describe_metrics,
    engagement_actions,
    weighted_engagement,
)
from threads_trend_hunter.utils import utcnow


def _post(likes=None, replies=None, reposts=None, quotes=None, views=None):
    return SimpleNamespace(
        likes=likes, replies=replies, reposts=reposts, quotes=quotes, views=views
    )


class SharedEngagementFormulaTests(unittest.TestCase):
    def test_actions_use_single_weight_table(self):
        self.assertEqual(engagement_actions(10, 2, 3, 4), 10 + 2 * 2.2 + 3 * 3.0 + 4 * 2.2)
        self.assertAlmostEqual(
            weighted_engagement(10, 2, 3, 4, 1000),
            engagement_actions(10, 2, 3, 4) + 1000 * 0.02,
        )

    def test_analytics_wrapper_matches_shared_formula(self):
        self.assertEqual(engagement_of(10, 2, 3, 4), round(engagement_actions(10, 2, 3, 4)))

    def test_describe_metrics_reuses_shared_formula(self):
        described = describe_metrics(10, 2, 3, 1000, quotes=4)
        self.assertEqual(described["quotes"], 4)
        self.assertAlmostEqual(described["engagement_actions"], engagement_actions(10, 2, 3, 4))
        self.assertAlmostEqual(described["engagement"], weighted_engagement(10, 2, 3, 4, 1000))


class EngagementRateTests(unittest.TestCase):
    def test_er_uses_only_posts_with_known_positive_views(self):
        posts = [
            _post(likes=100, replies=0, reposts=0, quotes=0, views=1000),
            _post(likes=50, replies=0, reposts=0, quotes=0, views=None),
            _post(likes=20, replies=0, reposts=0, quotes=0, views=0),
        ]
        block = _rate_block(posts)

        self.assertEqual(block["engagement_rate"], 10.0)
        self.assertEqual(block["engagement_rate_raw"], 10.0)
        self.assertFalse(block["engagement_rate_capped"])
        self.assertEqual(block["views_coverage"], round(1 / 3, 3))

    def test_er_is_capped_and_explained_when_weighted_actions_exceed_views(self):
        posts = [_post(likes=100, replies=50, reposts=0, quotes=0, views=100)]
        block = _rate_block(posts)

        self.assertEqual(block["engagement_rate"], 100.0)
        self.assertEqual(block["engagement_rate_raw"], 210.0)
        self.assertTrue(block["engagement_rate_capped"])
        self.assertEqual(block["views_coverage"], 1.0)

    def test_aggregate_uses_action_weights_and_rate_block(self):
        posts = [
            _post(likes=10, replies=2, reposts=3, quotes=4, views=1000),
            _post(likes=0, replies=0, reposts=0, quotes=0, views=None),
        ]
        summary = AnalyticsService._aggregate(None, posts)

        self.assertEqual(summary["engagement"], round(engagement_actions(10, 2, 3, 4)))
        self.assertEqual(summary["views_coverage"], 0.5)
        self.assertEqual(summary["engagement_rate"], round(engagement_actions(10, 2, 3, 4) / 1000 * 100, 2))


class EngagementSortTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()
        now = utcnow()
        with self.context.db.session() as session:
            session.add(
                TrendPost(
                    external_id="sort-marker-high-likes",
                    text="sort-marker A",
                    likes=100,
                    replies=0,
                    reposts=0,
                    quotes=0,
                    published_at=now,
                )
            )
            session.add(
                TrendPost(
                    external_id="sort-marker-high-quotes",
                    text="sort-marker B",
                    likes=50,
                    replies=0,
                    reposts=0,
                    quotes=40,
                    published_at=now,
                )
            )

    def tearDown(self):
        self.context.shutdown()
        self.tmp.cleanup()

    def test_engagement_sort_includes_quotes(self):
        rows = self.context.trends.list_trends(query="sort-marker", sort="engagement", limit=10)
        self.assertEqual(
            [row.external_id for row in rows],
            ["sort-marker-high-quotes", "sort-marker-high-likes"],
        )


class QuoteChangeSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()

    def tearDown(self):
        self.context.shutdown()
        self.tmp.cleanup()

    def _snapshot_count(self) -> int:
        with self.context.db.session() as session:
            return int(session.scalar(select(func.count(TrendSnapshot.id))) or 0)

    def test_quotes_only_change_creates_snapshot(self):
        item = dict(demo_trend_items()[0])
        before = self._snapshot_count()

        item["quotes"] = int(item["quotes"]) + 1
        self.context.trends._upsert([item])

        self.assertEqual(self._snapshot_count(), before + 1)


class EngagementTotalTests(unittest.TestCase):
    def test_engagement_total_matches_action_definition(self):
        trend = TrendPost(
            external_id="engagement-total",
            likes=10,
            replies=2,
            reposts=3,
            quotes=4,
            views=1000,
        )
        self.assertEqual(trend.engagement_total, round(engagement_actions(10, 2, 3, 4)))


if __name__ == "__main__":
    unittest.main()
