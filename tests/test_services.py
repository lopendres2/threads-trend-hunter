from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from threads_trend_hunter.context import create_context
from threads_trend_hunter.utils import utcnow


class ServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()

    def tearDown(self) -> None:
        self.context.shutdown()
        self.tmp.cleanup()

    def test_demo_seed_and_dedup(self):
        counts = self.context.trends.counts()
        self.assertEqual(counts["total"], 15)
        first = self.context.trends.collect()
        self.assertEqual(first.inserted, 0)
        self.assertEqual(self.context.trends.counts()["total"], 15)

    def test_period_filters(self):
        last_24 = self.context.trends.list_trends(period_hours=24, limit=100)
        last_week = self.context.trends.list_trends(period_hours=24 * 7, limit=100)
        last_month = self.context.trends.list_trends(period_hours=24 * 30, limit=100)
        self.assertGreater(len(last_24), 0)
        self.assertLess(len(last_24), len(last_week))
        self.assertLessEqual(len(last_week), len(last_month))

    def test_generation_fallback_and_editing(self):
        trend = self.context.trends.top_trends(1)[0]
        variants = self.context.generation.generate(trend.id, count=3)
        self.assertEqual(len(variants), 3)
        self.assertEqual(len({variant.text for variant in variants}), 3)
        self.assertTrue(all(len(variant.text) <= 500 for variant in variants))
        self.assertTrue(all(variant.source == "heuristic" for variant in variants))
        edited = self.context.generation.update_text(
            variants[0].id, "Новый текст поста для проверки.", status="saved"
        )
        self.assertEqual(edited.status, "saved")

    def test_schedule_requires_manual_approval_by_default(self):
        trend = self.context.trends.top_trends(1)[0]
        post = self.context.generation.generate(trend.id, count=3)[0]
        publication = self.context.publishing.schedule(
            post.id, utcnow() - timedelta(minutes=1)
        )
        self.assertTrue(publication.requires_manual_approval)
        result = self.context.publishing.process_due()
        self.assertEqual(result["awaiting"], 1)
        self.assertEqual(
            self.context.publishing.get(publication.id).status, "awaiting_approval"
        )

    def test_demo_publish_and_analytics(self):
        trend = self.context.trends.top_trends(1)[0]
        post = self.context.generation.generate(trend.id, count=3)[0]
        publication = self.context.publishing.publish_now(post.id)
        self.assertEqual(publication.status, "published")
        self.assertEqual(publication.source, "demo")
        self.assertTrue(publication.external_permalink.startswith("https://"))
        overview = self.context.analytics.overview(30)
        self.assertGreaterEqual(overview["summary"]["posts"], 5)
        self.assertTrue(overview["by_topic"])
        self.assertTrue(overview["top_posts"])

    def test_auto_publish_respects_per_post_manual_flag(self):
        self.context.settings.set("auto_publish_enabled", True)
        trend = self.context.trends.top_trends(1)[0]
        post = self.context.generation.generate(trend.id, count=3)[0]
        publication = self.context.publishing.schedule(
            post.id,
            utcnow() - timedelta(minutes=1),
            requires_manual_approval=True,
        )
        result = self.context.publishing.process_due()
        self.assertEqual(result["awaiting"], 1)
        self.assertEqual(
            self.context.publishing.get(publication.id).status, "awaiting_approval"
        )

    def test_auto_publish_sends_selected_non_manual_post(self):
        self.context.settings.set("auto_publish_enabled", True)
        trend = self.context.trends.top_trends(1)[0]
        post = self.context.generation.generate(trend.id, count=3)[0]
        publication = self.context.publishing.schedule(
            post.id,
            utcnow() - timedelta(minutes=1),
            requires_manual_approval=False,
        )
        result = self.context.publishing.process_due()
        self.assertEqual(result["published"], 1)
        saved = self.context.publishing.get(publication.id)
        self.assertEqual(saved.status, "published")
        self.assertEqual(saved.source, "demo")

    def test_editing_scheduled_variant_updates_publication(self):
        trend = self.context.trends.top_trends(1)[0]
        post = self.context.generation.generate(trend.id, count=3)[0]
        publication = self.context.publishing.schedule(
            post.id, utcnow() + timedelta(hours=2)
        )
        edited = self.context.generation.update_text(
            post.id, "Обновлённый текст запланированного поста.", status="saved"
        )
        self.assertEqual(edited.status, "scheduled")
        self.assertEqual(
            self.context.publishing.get(publication.id).text,
            "Обновлённый текст запланированного поста.",
        )

    def test_published_variant_cannot_be_edited(self):
        trend = self.context.trends.top_trends(1)[0]
        post = self.context.generation.generate(trend.id, count=3)[0]
        self.context.publishing.publish_now(post.id)
        with self.assertRaises(ValueError):
            self.context.generation.update_text(post.id, "Нельзя менять после публикации.")
    def test_backup_creates_file(self):
        path = self.context.backup.create(label="test")
        self.assertTrue(path.exists())
        self.assertGreater(path.stat().st_size, 0)

    def test_account_analysis_fallback(self):
        analysis = self.context.accounts.latest_analysis()
        self.assertIsNotNone(analysis)
        self.assertEqual(analysis.source, "heuristic")
        self.assertTrue(analysis.topics)
        self.assertTrue(analysis.summary)


if __name__ == "__main__":
    unittest.main()
