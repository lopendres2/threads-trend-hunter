from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import select

from threads_trend_hunter.context import create_context
from threads_trend_hunter.models import Account, AccountAnalysis

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None


class _ContextFixture:
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()

    def tearDown(self) -> None:
        self.context.shutdown()
        self.tmp.cleanup()

    def _create_account(self, user_id: str, username: str) -> int:
        with self.context.db.session() as session:
            account = Account(
                threads_user_id=user_id,
                username=username,
                name=username,
                is_active=True,
            )
            session.add(account)
            session.flush()
            return account.id

    def _create_analysis(self, account_id: int, *, tone: str) -> int:
        with self.context.db.session() as session:
            analysis = AccountAnalysis(
                account_id=account_id,
                topics=["вязание"],
                audience=f"аудитория {tone}",
                tone=tone,
                presentation="личные истории",
                best_topics=[],
                best_formats=[],
                summary=f"summary {tone}",
                style_prompt=f"style {tone}",
                model="test",
                source="heuristic",
            )
            session.add(analysis)
            session.flush()
            return analysis.id

    def _activate_only(self, account_id: int) -> None:
        with self.context.db.session() as session:
            for account in session.scalars(select(Account)).all():
                account.is_active = account.id == account_id

    def _generate_capturing_analysis(self, trend_id: int):
        captured = {}
        original = self.context.ai.generate_variants

        def fake(trend, analysis, *, count=3):
            captured["analysis"] = analysis
            return original(trend, analysis, count=count)

        with patch.object(self.context.ai, "generate_variants", side_effect=fake):
            posts = self.context.generation.generate(trend_id, count=3)
        return posts, captured.get("analysis")


class GenerationAccountBindingTests(_ContextFixture, unittest.TestCase):
    def test_generation_uses_analysis_of_active_account(self):
        self.context.settings.set("demo_mode", False)
        first_id = self._create_account("real-first", "first_master")
        second_id = self._create_account("real-second", "second_master")
        self._create_analysis(first_id, tone="FIRST_TONE")
        second_analysis_id = self._create_analysis(second_id, tone="SECOND_TONE")
        trend = self.context.trends.top_trends(1)[0]

        self._activate_only(first_id)
        _, first_analysis = self._generate_capturing_analysis(trend.id)
        self.assertEqual(first_analysis.account_id, first_id)
        self.assertEqual(first_analysis.tone, "FIRST_TONE")

        self._activate_only(second_id)
        posts, second_analysis = self._generate_capturing_analysis(trend.id)
        self.assertEqual(second_analysis.id, second_analysis_id)
        self.assertEqual(second_analysis.account_id, second_id)
        self.assertEqual(second_analysis.tone, "SECOND_TONE")
        self.assertTrue(all(post.account_id == second_id for post in posts))

    def test_generation_uses_active_demo_account_analysis(self):
        account = self.context.accounts.active_account()
        analysis = self.context.accounts.latest_analysis(account.id)
        trend = self.context.trends.top_trends(1)[0]

        posts, used = self._generate_capturing_analysis(trend.id)

        self.assertIsNotNone(account)
        self.assertIsNotNone(analysis)
        self.assertEqual(used.id, analysis.id)
        self.assertEqual(used.account_id, account.id)
        self.assertTrue(all(post.account_id == account.id for post in posts))

    def test_missing_active_analysis_does_not_fall_back_to_foreign_analysis(self):
        demo_account = self.context.accounts.active_account()
        self.assertIsNotNone(self.context.accounts.latest_analysis(demo_account.id))

        self.context.settings.set("demo_mode", False)
        real_id = self._create_account("real-without-analysis", "no_analysis_master")
        trend = self.context.trends.top_trends(1)[0]

        posts, used = self._generate_capturing_analysis(trend.id)

        self.assertIsNone(used)
        self.assertTrue(all(post.account_id == real_id for post in posts))

    def test_no_active_account_generates_without_analysis(self):
        self.context.settings.set("demo_mode", False)
        with self.context.db.session() as session:
            for account in session.scalars(select(Account)).all():
                account.is_active = False

        self.assertIsNone(self.context.accounts.active_account())
        trend = self.context.trends.top_trends(1)[0]

        posts, used = self._generate_capturing_analysis(trend.id)

        self.assertIsNone(used)
        self.assertEqual(len(posts), 3)
        self.assertTrue(all(post.account_id is None for post in posts))


@unittest.skipIf(QApplication is None, "PySide6 is not installed")
class GeneratorPageAccountHintTests(_ContextFixture, unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _page(self):
        from threads_trend_hunter.ui.pages.generator import GeneratorPage
        from threads_trend_hunter.ui.widgets import AppSignals

        return GeneratorPage(self.context, AppSignals())

    def test_refresh_uses_active_account_analysis(self):
        self.context.settings.set("demo_mode", False)
        real_id = self._create_account("ui-real", "ui_master")
        self._create_analysis(real_id, tone="UI_ACTIVE_TONE")

        page = self._page()
        page.refresh()

        self.assertIn("UI_ACTIVE_TONE", page.account_hint.text())
        page.deleteLater()

    def test_refresh_without_active_account_does_not_show_foreign_analysis(self):
        self.context.settings.set("demo_mode", False)
        with self.context.db.session() as session:
            for account in session.scalars(select(Account)).all():
                account.is_active = False

        page = self._page()
        page.refresh()

        hint = page.account_hint.text().lower()
        self.assertIn("не проанализирован", hint)
        page.deleteLater()


if __name__ == "__main__":
    unittest.main()
