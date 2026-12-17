from __future__ import annotations

import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import select

from threads_trend_hunter.context import create_context
from threads_trend_hunter.integrations.threads_api import ThreadsAPIError
from threads_trend_hunter.models import (
    Account,
    AccountAnalysis,
    GeneratedPost,
    Publication,
    TrendPost,
)
from threads_trend_hunter.services.scoring import classify_format, classify_topic
from threads_trend_hunter.utils import utcnow

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None


class _Fixture:
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()

    def tearDown(self) -> None:
        self.context.shutdown()
        self.tmp.cleanup()

    def _new_post(self) -> GeneratedPost:
        trend = self.context.trends.top_trends(1)[0]
        return self.context.generation.generate(trend.id, count=1)[0]

    def _post(self, post_id: int) -> GeneratedPost:
        with self.context.db.session() as session:
            return session.get(GeneratedPost, post_id)

    def _publication(self, publication_id: int) -> Publication:
        with self.context.db.session() as session:
            return session.get(Publication, publication_id)

    def _add_trend(
        self,
        marker: str,
        *,
        source: str = "threads_api",
        hours_old: float = 2,
        relevance: float = 55,
        collected_at=None,
    ) -> int:
        with self.context.db.session() as session:
            trend = TrendPost(
                external_id=f"stabilization-{marker}",
                source=source,
                text=f"stabilization {marker}",
                topic="сумки",
                published_at=utcnow() - timedelta(hours=hours_old),
                collected_at=collected_at or utcnow(),
                relevance_score=relevance,
                virality_score=50.0,
                trend_score=50.0,
                confidence="high",
            )
            session.add(trend)
            session.flush()
            return trend.id


class GenerationPublicationIntegrationTests(_Fixture, unittest.TestCase):
    def test_reject_preserves_published_post_and_publication(self):
        post = self._new_post()
        publication = self.context.publishing.publish_now(post.id)

        self.context.generation.reject(post.id)

        self.assertEqual(self._publication(publication.id).status, "published")
        self.assertEqual(self._post(post.id).status, "published")

    def test_reject_preserves_in_progress_and_uncertain_states(self):
        for status in ("publishing", "uncertain"):
            with self.subTest(status=status):
                post = self._new_post()
                publication = self.context.publishing.schedule(
                    post.id, utcnow() + timedelta(hours=1)
                )
                with self.context.db.session() as session:
                    stored_post = session.get(GeneratedPost, post.id)
                    stored_publication = session.get(Publication, publication.id)
                    stored_post.status = status
                    stored_publication.status = status

                self.context.generation.reject(post.id)

                self.assertEqual(self._post(post.id).status, status)
                self.assertEqual(self._publication(publication.id).status, status)

    def test_set_status_and_save_block_locked_posts(self):
        post = self._new_post()
        self.context.publishing.publish_now(post.id)

        with self.assertRaises(ValueError):
            self.context.generation.set_status(post.id, "draft")
        with self.assertRaises(ValueError):
            self.context.generation.save(post.id)

        self.assertEqual(self._post(post.id).status, "published")

        second = self._new_post()
        publication = self.context.publishing.schedule(
            second.id, utcnow() + timedelta(hours=1)
        )
        with self.context.db.session() as session:
            stored_post = session.get(GeneratedPost, second.id)
            stored_post.status = "saved"
            session.get(Publication, publication.id).status = "publishing"

        with self.assertRaises(ValueError):
            self.context.generation.set_status(second.id, "rejected")

        self.assertEqual(self._post(second.id).status, "saved")
        self.assertEqual(
            self._publication(publication.id).status, "publishing"
        )

    def test_update_text_syncs_failed_publication_and_reschedule_uses_it(self):
        post = self._new_post()
        with patch(
            "threads_trend_hunter.services.publishing.demo_publish",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertRaises(RuntimeError):
                self.context.publishing.publish_now(post.id)

        publication = self.context.publishing.for_generated_post(post.id)
        self.assertEqual(publication.status, "failed")
        self.assertEqual(self._post(post.id).status, "failed")

        text = "Новый текст про вязание крючком: схема, пряжа и подробный разбор."
        edited = self.context.generation.update_text(
            post.id, text, status="saved"
        )

        self.assertEqual(edited.status, "saved")
        synced = self._publication(publication.id)
        self.assertEqual(synced.status, "failed")
        self.assertEqual(synced.text, text)

        moved = self.context.publishing.reschedule(
            publication.id, utcnow() + timedelta(hours=2)
        )

        self.assertEqual(moved.status, "scheduled")
        self.assertEqual(moved.text, text)
        source_trend = self.context.trends.get(post.trend_post_id)
        expected_topic = (
            source_trend.topic if source_trend is not None else classify_topic(text)
        )
        self.assertEqual(moved.topic, expected_topic)
        self.assertEqual(moved.format, classify_format(text))
        self.assertEqual(self._post(post.id).status, "scheduled")

    def test_publish_syncs_post_status_while_sending(self):
        post = self._new_post()
        observed: dict[str, str] = {}

        def fake_demo_publish(text: str) -> dict[str, str]:
            with self.context.db.session() as session:
                stored_post = session.get(GeneratedPost, post.id)
                stored_publication = session.scalar(
                    select(Publication).where(
                        Publication.generated_post_id == post.id
                    )
                )
                observed["post"] = stored_post.status
                observed["publication"] = stored_publication.status
            return {
                "id": "stabilization-demo-id",
                "permalink": "https://threads.net/p/stabilization-demo-id",
            }

        with patch(
            "threads_trend_hunter.services.publishing.demo_publish",
            side_effect=fake_demo_publish,
        ):
            publication = self.context.publishing.publish_now(post.id)

        self.assertEqual(observed, {"post": "publishing", "publication": "publishing"})
        self.assertEqual(publication.status, "published")
        self.assertEqual(self._post(post.id).status, "published")

    def test_rate_limit_restores_previous_post_status(self):
        post = self._new_post()
        publication = self.context.publishing.schedule(
            post.id, utcnow() + timedelta(hours=1)
        )
        error = ThreadsAPIError(
            "Rate limit reached",
            status_code=429,
            error_code=4,
            retry_after=60,
        )
        with patch(
            "threads_trend_hunter.services.publishing.demo_publish",
            side_effect=error,
        ):
            with self.assertRaises(ThreadsAPIError):
                self.context.publishing.publish_publication(publication.id)

        saved = self._publication(publication.id)
        self.assertEqual(saved.status, "scheduled")
        self.assertEqual(saved.attempts, 0)
        self.assertEqual(self._post(post.id).status, "scheduled")

    def test_schedule_blocks_publishing_publication_without_overwrite(self):
        post = self._new_post()
        publication = self.context.publishing.schedule(
            post.id, utcnow() + timedelta(hours=1)
        )
        with self.context.db.session() as session:
            stored_post = session.get(GeneratedPost, post.id)
            stored_publication = session.get(Publication, publication.id)
            stored_post.status = "publishing"
            stored_publication.status = "publishing"
            stored_publication.attempts = 2
            stored_publication.text = "Текст уже отправляется."
            stored_publication.requires_manual_approval = True

        with self.assertRaisesRegex(ValueError, "выполняется"):
            self.context.publishing.schedule(
                post.id,
                utcnow() + timedelta(hours=3),
                requires_manual_approval=False,
            )

        saved = self._publication(publication.id)
        self.assertEqual(saved.status, "publishing")
        self.assertEqual(saved.attempts, 2)
        self.assertEqual(saved.text, "Текст уже отправляется.")
        self.assertTrue(saved.requires_manual_approval)
        self.assertEqual(self._post(post.id).status, "publishing")


class AnalyticsAndTrendScopeTests(_Fixture, unittest.TestCase):
    def test_overview_new_trends_excludes_demo_in_real_mode(self):
        with self.context.db.session() as session:
            for trend in session.scalars(select(TrendPost)).all():
                trend.collected_at = utcnow() - timedelta(days=60)
        self._add_trend("overview-demo-new", source="demo")
        self._add_trend("overview-api-new", source="threads_api")
        self._add_trend(
            "overview-api-old",
            source="threads_api",
            collected_at=utcnow() - timedelta(days=60),
        )
        self.context.settings.set("demo_mode", False)

        real = self.context.analytics.overview(30)

        self.assertFalse(real["demo_mode"])
        self.assertEqual(real["new_trends"], 1)

        self.context.settings.set("demo_mode", True)
        demo = self.context.analytics.overview(30)

        self.assertTrue(demo["demo_mode"])
        self.assertEqual(demo["new_trends"], 2)

    def test_trend_list_excludes_demo_without_explicit_filter(self):
        real_id = self._add_trend("list-api")

        without_demo = self.context.trends.list_trends(
            include_demo=False, limit=100
        )
        explicit_demo = self.context.trends.list_trends(
            include_demo=False, source="demo", limit=100
        )

        self.assertNotIn("demo", {trend.source for trend in without_demo})
        self.assertIn(real_id, {trend.id for trend in without_demo})
        self.assertTrue(explicit_demo)
        self.assertEqual(
            {trend.source for trend in explicit_demo}, {"demo"}
        )


class AccountAnalysisTransactionTests(_Fixture, unittest.TestCase):
    def test_analyze_closes_db_session_during_ai_call(self):
        original = self.context.accounts.active_account()
        checked_out: list[int] = []

        def fake(profile, posts):
            checked_out.append(self.context.db.engine.pool.checkedout())
            return {
                "summary": "Свежий анализ",
                "topics": ["сумки"],
                "best_topics": ["сумки"],
                "best_formats": ["пост"],
                "audience": "аудитория",
                "tone": "тон",
                "presentation": "подача",
                "style_prompt": "стиль",
                "source": "ai",
            }

        with patch.object(
            self.context.ai, "analyze_account", side_effect=fake
        ):
            analysis = self.context.accounts.analyze_account(self.context.ai)

        self.assertEqual(checked_out, [0])
        self.assertEqual(analysis.account_id, original.id)
        self.assertEqual(analysis.summary, "Свежий анализ")
        self.assertEqual(analysis.source, "ai")

    def test_analyze_keeps_original_binding_when_account_switched(self):
        original = self.context.accounts.active_account()

        def fake(profile, posts):
            with self.context.db.session() as session:
                stored = session.get(Account, original.id)
                stored.is_active = False
                session.add(
                    Account(
                        threads_user_id="stabilization-switched",
                        username="switched",
                        name="switched",
                        is_active=True,
                    )
                )
            return {"summary": "Анализ исходного аккаунта", "source": "ai"}

        with patch.object(
            self.context.ai, "analyze_account", side_effect=fake
        ):
            analysis = self.context.accounts.analyze_account(self.context.ai)

        self.assertEqual(analysis.account_id, original.id)
        self.assertEqual(analysis.summary, "Анализ исходного аккаунта")

    def test_analyze_account_deleted_during_ai_call_saves_without_reference(self):
        original = self.context.accounts.active_account()

        def fake(profile, posts):
            with self.context.db.session() as session:
                session.delete(session.get(Account, original.id))
            return {"summary": "Анализ удалённого аккаунта", "source": "ai"}

        with patch.object(
            self.context.ai, "analyze_account", side_effect=fake
        ):
            analysis = self.context.accounts.analyze_account(self.context.ai)

        self.assertIsNone(analysis.account_id)
        with self.context.db.session() as session:
            stored = session.get(AccountAnalysis, analysis.id)
            self.assertIsNotNone(stored)
            self.assertIsNone(stored.account_id)
            self.assertIsNone(session.get(Account, original.id))


@unittest.skipIf(QApplication is None, "PySide6 is not installed")
class StabilizationUiTests(_Fixture, unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_generator_hides_demo_trends_in_real_mode(self):
        from threads_trend_hunter.ui.pages.generator import GeneratorPage
        from threads_trend_hunter.ui.widgets import AppSignals

        with self.context.db.session() as session:
            for trend in session.scalars(select(TrendPost)).all():
                trend.published_at = utcnow() - timedelta(days=30)
        real_id = self._add_trend("generator-real")
        self.context.settings.set("demo_mode", False)

        page = GeneratorPage(self.context, AppSignals())
        page.refresh()

        self.assertEqual(page.trend_combo.count(), 1)
        self.assertEqual(page.trend_combo.itemData(0), real_id)
        self.assertNotIn("ДЕМО", page.trend_combo.itemText(0))
        page.deleteLater()

    def test_analytics_page_uses_active_account_analysis(self):
        from threads_trend_hunter.ui.pages.analytics import AnalyticsPage
        from threads_trend_hunter.ui.widgets import AppSignals

        self.context.settings.set("demo_mode", False)
        now = utcnow()
        with self.context.db.session() as session:
            active = Account(
                threads_user_id="stabilization-active",
                username="active",
                name="Active",
                is_active=True,
            )
            old = Account(
                threads_user_id="stabilization-old",
                username="old",
                name="Old",
                is_active=False,
            )
            session.add_all([active, old])
            session.flush()
            session.add(
                AccountAnalysis(
                    account_id=active.id,
                    summary="Активный анализ",
                    created_at=now - timedelta(minutes=5),
                )
            )
            session.add(
                AccountAnalysis(
                    account_id=old.id,
                    summary="Чужой анализ",
                    created_at=now,
                )
            )

        page = AnalyticsPage(self.context, AppSignals())
        page.refresh()

        self.assertEqual(page.analysis_text.text(), "Активный анализ")
        page.deleteLater()


if __name__ == "__main__":
    unittest.main()
