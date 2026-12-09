from __future__ import annotations

import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from threads_trend_hunter.context import create_context
from threads_trend_hunter.models import TrendPost
from threads_trend_hunter.utils import utcnow

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication, QLabel
except ImportError:  # pragma: no cover
    QApplication = None
    QLabel = None


class _ContextFixture:
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()

    def tearDown(self) -> None:
        self.context.shutdown()
        self.tmp.cleanup()

    def _add_trend(
        self,
        marker: str,
        *,
        hours_old: float,
        relevance: float,
        topic: str = "сумки",
    ) -> int:
        with self.context.db.session() as session:
            trend = TrendPost(
                external_id=f"filter-{marker}",
                source="threads_api",
                text=f"filter-marker {marker}",
                topic=topic,
                published_at=utcnow() - timedelta(hours=hours_old),
                relevance_score=relevance,
                virality_score=50.0,
                trend_score=50.0,
                confidence="high",
            )
            session.add(trend)
            session.flush()
            return trend.id


class TrendGenerationFilterTests(_ContextFixture, unittest.TestCase):
    def test_old_trends_are_excluded(self):
        fresh = self._add_trend("old-fresh", hours_old=10, relevance=50)
        old = self._add_trend("old-stale", hours_old=24 * 8, relevance=50)

        rows = self.context.trends.list_trends(
            period_hours=24 * 7,
            min_relevance=35,
            query="filter-marker",
        )
        ids = {trend.id for trend in rows}

        self.assertIn(fresh, ids)
        self.assertNotIn(old, ids)

    def test_low_relevance_trends_are_excluded(self):
        relevant = self._add_trend("relevance-ok", hours_old=10, relevance=50)
        irrelevant = self._add_trend("relevance-low", hours_old=10, relevance=20)

        rows = self.context.trends.list_trends(
            period_hours=24 * 7,
            min_relevance=35,
            query="filter-marker",
        )
        ids = {trend.id for trend in rows}

        self.assertIn(relevant, ids)
        self.assertNotIn(irrelevant, ids)

    def test_fresh_relevant_trend_is_kept(self):
        trend_id = self._add_trend("kept", hours_old=5, relevance=55)

        rows = self.context.trends.list_trends(
            period_hours=24 * 7,
            min_relevance=35,
            query="filter-marker",
        )

        self.assertEqual([trend.id for trend in rows], [trend_id])

    def test_default_query_keeps_full_list_for_other_pages(self):
        fresh = self._add_trend("full-fresh", hours_old=5, relevance=55)
        old = self._add_trend("full-old", hours_old=24 * 8, relevance=55)
        low = self._add_trend("full-low", hours_old=5, relevance=20)

        rows = self.context.trends.list_trends(limit=100, query="filter-marker")
        ids = {trend.id for trend in rows}

        self.assertIn(fresh, ids)
        self.assertIn(old, ids)
        self.assertIn(low, ids)


@unittest.skipIf(QApplication is None, "PySide6 is not installed")
class GeneratorTrendFilterUiTests(_ContextFixture, unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _page(self):
        from threads_trend_hunter.ui.pages.generator import GeneratorPage
        from threads_trend_hunter.ui.widgets import AppSignals

        return GeneratorPage(self.context, AppSignals())

    def _make_all_demo_trends_old(self) -> None:
        with self.context.db.session() as session:
            for trend in session.scalars(select(TrendPost)).all():
                trend.published_at = utcnow() - timedelta(days=30)

    def test_generator_only_loads_eligible_trend(self):
        self._make_all_demo_trends_old()
        eligible = self._add_trend("ui-eligible", hours_old=5, relevance=55)
        self._add_trend("ui-old", hours_old=24 * 8, relevance=55)
        self._add_trend("ui-low", hours_old=5, relevance=20)

        page = self._page()
        page.refresh()

        self.assertEqual(page.trend_combo.count(), 1)
        self.assertEqual(page.current_trend_id, eligible)
        page.deleteLater()

    def test_generator_shows_message_when_no_eligible_trends(self):
        from threads_trend_hunter.ui.pages.generator import GENERATOR_EMPTY_TEXT

        self._make_all_demo_trends_old()

        page = self._page()
        page.refresh()

        self.assertEqual(page.trend_combo.count(), 0)
        self.assertIsNone(page.current_trend_id)
        self.assertEqual(page.original_text.text(), GENERATOR_EMPTY_TEXT)
        labels = [label.text() for label in page.findChildren(QLabel)]
        self.assertIn(GENERATOR_EMPTY_TEXT, labels)
        page.deleteLater()


if __name__ == "__main__":
    unittest.main()
