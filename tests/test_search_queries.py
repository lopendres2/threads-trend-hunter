from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from threads_trend_hunter.context import create_context
from threads_trend_hunter.services.ai import (
    AIService,
    QUERY_SUGGESTION_MAX,
    QUERY_SUGGESTION_MIN,
    clean_search_queries,
    heuristic_search_queries,
)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox
except ImportError:  # pragma: no cover
    Qt = None
    QApplication = None
    QInputDialog = None
    QMessageBox = None

FAKE_KEY = "sk-FAKE-QUERY-SECRET-1234567890"

RU_PROFILE = {
    "username": "demo_master",
    "name": "Мастер",
    "threads_biography": "Вяжу сумки и аксессуары ручной работы из натуральной пряжи.",
    "followers_count": 120,
}
RU_POSTS = [
    {
        "text": "Связала новую сумку крючком из плотной пряжи и показываю процесс.",
        "likes": 20,
        "replies": 3,
        "reposts": 1,
    },
    {
        "text": "Брошки ручной работы и вязаные аксессуары для осеннего образа.",
        "likes": 10,
        "replies": 2,
        "reposts": 0,
    },
]
EN_PROFILE = {
    "username": "demo_maker",
    "name": "Maker",
    "threads_biography": "Handmade crochet bags and cozy accessories from natural yarn.",
    "followers_count": 80,
}
EN_POSTS = [
    {
        "text": "Finished a crochet tote bag from chunky cotton yarn and showing the process.",
        "likes": 12,
        "replies": 2,
        "reposts": 0,
    }
]


class _Settings:
    def __init__(self, values=None) -> None:
        self.values = values or {}

    def get(self, name, default=None):
        return self.values.get(name, default)


class _Secrets:
    def __init__(self, values=None) -> None:
        self.values = values or {}

    def get(self, name):
        return self.values.get(name)


def _service(*, configured: bool) -> AIService:
    secrets = {"openai_api_key": FAKE_KEY} if configured else {}
    return AIService(_Settings(), _Secrets(secrets))


class SearchQueryAIServiceTests(unittest.TestCase):
    def test_ai_generation_returns_cleaned_queries(self):
        service = _service(configured=True)
        with patch.object(
            service,
            "_chat_json",
            return_value={
                "queries": [
                    "вязаные сумки крючком",
                    "сумки шоппер ручной работы",
                    "вязаные аксессуары из пряжи",
                    "идеи вязаных подарков",
                    "уютные вязаные вещи для дома",
                ]
            },
        ) as chat:
            result = service.suggest_search_queries(RU_PROFILE, RU_POSTS, limit=5)

        self.assertEqual(result["source"], "ai")
        self.assertEqual(result["language"], "ru")
        self.assertEqual(len(result["queries"]), 5)
        self.assertEqual(result["queries"][0], "вязаные сумки крючком")
        chat.assert_called_once()

    def test_local_fallback_works_without_api_key(self):
        service = _service(configured=False)
        with patch.object(
            service, "_chat_json", side_effect=AssertionError("API must not be called")
        ):
            result = service.suggest_search_queries(RU_PROFILE, RU_POSTS)

        self.assertEqual(result["source"], "heuristic")
        self.assertNotIn("_error", result)
        self.assertGreaterEqual(len(result["queries"]), QUERY_SUGGESTION_MIN)
        self.assertLessEqual(len(result["queries"]), QUERY_SUGGESTION_MAX)

    def test_ai_failure_falls_back_and_redacts_secret(self):
        service = _service(configured=True)
        with patch.object(
            service, "_chat_json", side_effect=RuntimeError(f"bad key {FAKE_KEY}")
        ):
            with self.assertLogs("threads_trend_hunter.ai", level="WARNING") as logs:
                result = service.suggest_search_queries(RU_PROFILE, RU_POSTS)

        output = "\n".join(logs.output)
        self.assertEqual(result["source"], "heuristic")
        self.assertIn("RuntimeError", result["_error"])
        self.assertNotIn(FAKE_KEY, result["_error"])
        self.assertNotIn(FAKE_KEY, output)
        self.assertGreaterEqual(len(result["queries"]), QUERY_SUGGESTION_MIN)

    def test_ai_queries_are_supplemented_by_local_fallback(self):
        service = _service(configured=True)
        with patch.object(
            service,
            "_chat_json",
            return_value={
                "queries": [
                    "вязаные сумки крючком",
                    "сумки шоппер ручной работы",
                ]
            },
        ):
            result = service.suggest_search_queries(RU_PROFILE, RU_POSTS, limit=5)

        self.assertEqual(result["source"], "ai")
        self.assertEqual(len(result["queries"]), 5)
        self.assertEqual(result["queries"][0], "вязаные сумки крючком")
        self.assertEqual(result["queries"][1], "сумки шоппер ручной работы")

    def test_clean_search_queries_deduplicates_and_filters(self):
        cleaned = clean_search_queries(
            [
                "  Вязание   крючком ",
                "вязание крючком",
                "вязание",
                "handmade",
                "",
                "!!!",
                "#Вязание крючком",
                "Вязание спицами",
            ],
            language="ru",
            limit=10,
        )

        self.assertEqual(cleaned, ["Вязание крючком", "Вязание спицами"])

    def test_suggestion_limit_is_bounded(self):
        service = _service(configured=False)

        self.assertEqual(
            len(service.suggest_search_queries(RU_PROFILE, RU_POSTS, limit=6)["queries"]),
            6,
        )
        self.assertEqual(
            len(service.suggest_search_queries(RU_PROFILE, RU_POSTS, limit=99)["queries"]),
            QUERY_SUGGESTION_MAX,
        )
        self.assertEqual(
            len(service.suggest_search_queries(RU_PROFILE, RU_POSTS, limit=1)["queries"]),
            QUERY_SUGGESTION_MIN,
        )

    def test_language_is_detected_and_enforced(self):
        service = _service(configured=False)

        ru_result = service.suggest_search_queries(RU_PROFILE, RU_POSTS)
        en_result = service.suggest_search_queries(EN_PROFILE, EN_POSTS)

        self.assertEqual(ru_result["language"], "ru")
        self.assertTrue(ru_result["queries"])
        self.assertTrue(
            all(any("а" <= ch.lower() <= "я" for ch in query) for query in ru_result["queries"])
        )
        self.assertEqual(en_result["language"], "en")
        self.assertTrue(en_result["queries"])
        for query in en_result["queries"]:
            self.assertRegex(query, r"[A-Za-z]")
            self.assertNotRegex(query, r"[А-Яа-яЁё]")

    def test_wrong_language_ai_queries_are_filtered(self):
        service = _service(configured=True)
        with patch.object(
            service,
            "_chat_json",
            return_value={
                "queries": [
                    "english query only",
                    "вязание крючком для начинающих",
                    "вязание",
                    "",
                ]
            },
        ):
            result = service.suggest_search_queries(RU_PROFILE, RU_POSTS, limit=5)

        self.assertEqual(result["source"], "ai")
        self.assertEqual(result["queries"][0], "вязание крючком для начинающих")
        self.assertNotIn("english query only", result["queries"])
        self.assertEqual(len(result["queries"]), 5)
        self.assertTrue(
            all(any("а" <= ch.lower() <= "я" for ch in query) for query in result["queries"])
        )

    def test_fallback_uses_topics_and_characteristic_vocabulary(self):
        profile = dict(RU_PROFILE, threads_biography="Делаю брошки и вяжу сумки.")
        posts = [
            {"text": "Брошки ручной работы сегодня особенно удались.", "likes": 5},
            {"text": "Новые брошки и вязание крючком.", "likes": 3},
            {"text": "Брошки из пряжи для осени.", "likes": 2},
        ]

        queries = heuristic_search_queries(
            profile, posts, {"topics": ["сумки"]}, limit=10
        )
        lowered = [query.casefold() for query in queries]

        self.assertTrue(any("сумк" in query for query in lowered))
        self.assertTrue(any("брошки" in query for query in lowered))

    def test_existing_keywords_untouched_by_ai_service(self):
        settings = _Settings({"keywords": ["старый запрос"]})
        service = AIService(settings, _Secrets({}))
        service.suggest_search_queries(RU_PROFILE, RU_POSTS)
        self.assertEqual(settings.values["keywords"], ["старый запрос"])


class SearchQueryServiceIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()

    def tearDown(self) -> None:
        self.context.shutdown()
        self.tmp.cleanup()

    def test_account_service_suggests_and_keeps_old_keywords(self):
        old_keywords = self.context.settings.get_list("keywords")
        self.context.secrets.delete("openai_api_key")

        result = self.context.accounts.suggest_search_queries(self.context.ai)

        self.assertGreaterEqual(len(result["queries"]), QUERY_SUGGESTION_MIN)
        self.assertLessEqual(len(result["queries"]), QUERY_SUGGESTION_MAX)
        self.assertEqual(self.context.settings.get_list("keywords"), old_keywords)

    def test_trend_service_set_keywords_deduplicates_and_limits(self):
        saved = self.context.trends.set_keywords(
            ["  вязаные сумки  ", "вязаные сумки", "", "вязаные сумки крючком"]
        )

        self.assertEqual(
            saved, ["вязаные сумки", "вязаные сумки крючком"]
        )
        self.assertEqual(self.context.settings.get_list("keywords"), saved)

        many = [f"запрос номер {index}" for index in range(25)]
        saved_many = self.context.trends.set_keywords(many)
        self.assertEqual(len(saved_many), 20)
        self.assertEqual(self.context.settings.get_list("keywords"), saved_many)

    def test_trend_service_set_keywords_rejects_empty_input(self):
        old_keywords = self.context.settings.get_list("keywords")
        with self.assertRaises(ValueError):
            self.context.trends.set_keywords(["", "   "])
        self.assertEqual(self.context.settings.get_list("keywords"), old_keywords)


@unittest.skipIf(QApplication is None, "PySide6 is not installed")
class SettingsPageSearchQueryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        from threads_trend_hunter.ui.pages.settings import SettingsPage
        from threads_trend_hunter.ui.widgets import AppSignals

        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()
        self.signals = AppSignals()
        self.page = SettingsPage(self.context, self.signals)
        self.page.refresh()
        self.old_keywords = self.context.settings.get_list("keywords")
        self.old_text = self.page.keywords_edit.toPlainText()

    def tearDown(self) -> None:
        self.page.deleteLater()
        self.context.shutdown()
        self.tmp.cleanup()

    def _suggestions(self) -> None:
        self.page._on_suggestions(
            {
                "queries": [
                    "вязаные сумки крючком",
                    "сумки шоппер ручной работы",
                    "вязаные аксессуары из пряжи",
                ],
                "source": "heuristic",
                "language": "ru",
            }
        )

    def _checked_queries(self) -> list[str]:
        result = []
        for index in range(self.page.query_suggestions.count()):
            item = self.page.query_suggestions.item(index)
            if item.checkState() == Qt.CheckState.Checked:
                result.append(item.text())
        return result

    def test_suggestions_do_not_change_current_keywords(self):
        self._suggestions()

        self.assertEqual(self.page.query_suggestions.count(), 3)
        self.assertTrue(
            all(
                self.page.query_suggestions.item(index).checkState()
                == Qt.CheckState.Checked
                for index in range(3)
            )
        )
        self.assertEqual(self.context.settings.get_list("keywords"), self.old_keywords)
        self.assertEqual(self.page.keywords_edit.toPlainText(), self.old_text)
        self.assertIn("не изменены", self.page.suggestion_status.text())
        self.assertTrue(self.page.apply_suggestions_button.isEnabled())

    def test_edit_and_delete_suggestions(self):
        self._suggestions()
        first = self.page.query_suggestions.item(0)
        self.page.query_suggestions.setCurrentItem(first)
        first.setSelected(True)

        with patch.object(
            QInputDialog,
            "getText",
            return_value=("отредактированный запрос для вязания", True),
        ):
            self.page._edit_suggestion()

        self.assertEqual(first.text(), "отредактированный запрос для вязания")
        self.assertEqual(self.context.settings.get_list("keywords"), self.old_keywords)

        first.setSelected(True)
        self.page._delete_suggestions()
        self.assertEqual(self.page.query_suggestions.count(), 2)
        self.assertEqual(self.context.settings.get_list("keywords"), self.old_keywords)
        self.assertEqual(self.page.keywords_edit.toPlainText(), self.old_text)

    def test_apply_preserves_old_queries_until_confirmed(self):
        self._suggestions()
        self.page.query_suggestions.item(1).setCheckState(Qt.CheckState.Unchecked)
        expected = self.page.query_suggestions.item(0).text(), self.page.query_suggestions.item(2).text()
        changed: list[bool] = []
        self.signals.data_changed.connect(lambda: changed.append(True))

        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Cancel,
        ) as question:
            self.page._apply_suggestions()

        question.assert_called_once()
        self.assertEqual(self.context.settings.get_list("keywords"), self.old_keywords)
        self.assertEqual(self.page.keywords_edit.toPlainText(), self.old_text)
        self.assertEqual(changed, [])

        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self.page._apply_suggestions()

        self.assertEqual(self.context.settings.get_list("keywords"), list(expected))
        self.assertEqual(
            self.page.keywords_edit.toPlainText().splitlines(), list(expected)
        )
        self.assertEqual(changed, [True])

    def test_apply_without_checked_queries_does_nothing(self):
        self._suggestions()
        for index in range(self.page.query_suggestions.count()):
            self.page.query_suggestions.item(index).setCheckState(
                Qt.CheckState.Unchecked
            )
        self.assertFalse(self.page.apply_suggestions_button.isEnabled())

        with patch.object(QMessageBox, "information") as information:
            self.page._apply_suggestions()

        information.assert_called_once()
        self.assertEqual(self.context.settings.get_list("keywords"), self.old_keywords)
        self.assertEqual(self.page.keywords_edit.toPlainText(), self.old_text)

    def test_suggest_queries_flow_populates_without_changing_settings(self):
        payload = {
            "queries": ["вязаные сумки крючком", "сумки шоппер ручной работы"],
            "source": "ai",
            "language": "ru",
        }
        captured: list[bool] = []

        def run_task_sync(fn, on_result=None, *, on_error=None, on_done=None):
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001
                if on_error:
                    on_error(str(exc))
            else:
                if on_result:
                    on_result(result)
            finally:
                if on_done:
                    on_done()

        with patch.object(
            self.context.accounts,
            "suggest_search_queries",
            return_value=payload,
        ) as suggest, patch.object(
            self.page, "run_task", side_effect=run_task_sync
        ):
            self.page._suggest_queries()
            captured.append(self.page.suggest_button.isEnabled())

        suggest.assert_called_once()
        self.assertEqual(self.page.query_suggestions.count(), 2)
        self.assertEqual(self.page.query_suggestions.item(0).text(), "вязаные сумки крючком")
        self.assertEqual(self.page.keywords_edit.toPlainText(), self.old_text)
        self.assertEqual(self.context.settings.get_list("keywords"), self.old_keywords)
        self.assertEqual(captured, [True])
        self.assertIn("AI", self.page.suggestion_status.text())

    def test_suggest_queries_flow_shows_local_fallback_status(self):
        payload = {
            "queries": ["вязаные сумки крючком"],
            "source": "heuristic",
            "language": "ru",
            "_error": "RuntimeError: bad key ***",
        }
        self.page._on_suggestions(payload)
        status = self.page.suggestion_status.text()
        self.assertIn("локальный подбор", status)
        self.assertIn("AI недоступен", status)
        self.assertEqual(self.context.settings.get_list("keywords"), self.old_keywords)


if __name__ == "__main__":
    unittest.main()
