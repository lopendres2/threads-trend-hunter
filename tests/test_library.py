from __future__ import annotations

import os
import tempfile
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import select

from threads_trend_hunter.context import create_context
from threads_trend_hunter.models import GeneratedPost, Publication, TrendPost
from threads_trend_hunter.services.generation import (
    DELETABLE_STATUSES,
    VARIANT_STATUS_LABELS,
)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton
except ImportError:  # pragma: no cover
    QApplication = None
    QLabel = None
    QMessageBox = None
    QPushButton = None


class LibraryFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.context = create_context(Path(self.tmp.name), test_mode=True)

    def tearDown(self) -> None:
        self.context.shutdown()
        self.tmp.cleanup()

    def add_post(
        self,
        text: str,
        *,
        status: str = "saved",
        source: str = "ai",
        with_trend: bool = True,
        publication_status: str | None = None,
        permalink: str = "",
        publication_source: str = "threads_api",
        updated_at: datetime | None = None,
    ) -> tuple[int, int | None]:
        with self.context.db.session() as session:
            trend_id = None
            if with_trend:
                trend = TrendPost(
                    external_id=f"library-{uuid.uuid4().hex}",
                    source="demo",
                    text="Исходный тренд",
                    topic="Тестовая тема",
                )
                session.add(trend)
                session.flush()
                trend_id = trend.id
            post = GeneratedPost(
                trend_post_id=trend_id,
                text=text,
                status=status,
                source=source,
                variant_index=1,
                generation_key=uuid.uuid4().hex[:8],
            )
            if updated_at is not None:
                post.created_at = updated_at
                post.updated_at = updated_at
            session.add(post)
            session.flush()
            post_id = post.id
            if publication_status:
                session.add(
                    Publication(
                        generated_post_id=post_id,
                        text=text,
                        status=publication_status,
                        external_permalink=permalink,
                        source=publication_source,
                    )
                )
            session.flush()
        return post_id, trend_id


class LibraryServiceTests(LibraryFixture):
    def test_old_saved_idea_from_previous_generation_is_listed(self):
        post_id, _ = self.add_post(
            "старая сохранённая идея",
            status="saved",
            updated_at=datetime(2020, 1, 2, 3, 4, 5),
        )

        items = self.context.generation.library()

        self.assertEqual([post.id for post in items], [post_id])

    def test_library_lists_every_supported_status(self):
        for status in VARIANT_STATUS_LABELS:
            self.add_post(f"идея {status}", status=status)

        items = self.context.generation.library(limit=100)

        self.assertEqual({post.status for post in items}, set(VARIANT_STATUS_LABELS))

    def test_search_status_and_source_filters(self):
        self.add_post("уникальныймаркер для поиска", status="saved", source="ai")
        self.add_post("другой текст", status="draft", source="heuristic")
        self.add_post("третий текст", status="saved", source="heuristic")

        self.assertEqual(len(self.context.generation.library(query="уникальныймаркер")), 1)
        self.assertEqual(len(self.context.generation.library(status="draft")), 1)
        self.assertEqual(len(self.context.generation.library(source="heuristic")), 2)
        self.assertEqual(
            len(
                self.context.generation.library(
                    status="saved", source="heuristic"
                )
            ),
            1,
        )

    def test_library_counts_include_zeroes_and_total(self):
        self.add_post("черновик", status="draft")
        self.add_post("сохранён", status="saved")
        self.add_post("выбран", status="selected")
        self.add_post("опубликован", status="published")

        counts = self.context.generation.library_counts()

        self.assertEqual(counts["total"], 4)
        self.assertEqual(counts["draft"], 1)
        self.assertEqual(counts["saved"], 1)
        self.assertEqual(counts["selected"], 1)
        self.assertEqual(counts["published"], 1)
        for status in VARIANT_STATUS_LABELS:
            self.assertIn(status, counts)
        self.assertEqual(counts["failed"], 0)

    def test_idea_without_trend_and_publication_is_returned(self):
        post_id, _ = self.add_post(
            "идея без источника",
            with_trend=False,
            publication_status=None,
        )

        items = self.context.generation.library()

        self.assertEqual(len(items), 1)
        post = items[0]
        self.assertEqual(post.id, post_id)
        self.assertIsNone(post.trend)
        self.assertIsNone(post.publication)

    def test_library_loads_trend_and_publication_for_detached_post(self):
        post_id, trend_id = self.add_post(
            "идея с публикацией",
            status="published",
            publication_status="published",
            permalink="https://www.threads.net/@user/post/abc",
        )

        post = self.context.generation.library()[0]

        self.assertEqual(post.id, post_id)
        self.assertIsNotNone(post.trend)
        self.assertEqual(post.trend.id, trend_id)
        self.assertIsNotNone(post.publication)
        self.assertEqual(post.publication.status, "published")

    def test_edit_draft_saves_new_text_via_service(self):
        post_id, _ = self.add_post("старый текст", status="draft")

        edited = self.context.generation.update_text(post_id, "новый текст")

        self.assertEqual(edited.text, "новый текст")
        self.assertEqual(edited.status, "draft")
        stored = self.context.generation.get(post_id)
        self.assertEqual(stored.text, "новый текст")
        self.assertEqual(self.context.generation.library()[0].text, "новый текст")

    def test_published_text_cannot_be_edited(self):
        post_id, _ = self.add_post(
            "опубликованный текст",
            status="published",
            publication_status="published",
        )

        with self.assertRaises(ValueError):
            self.context.generation.update_text(post_id, "нельзя менять")

        self.assertEqual(
            self.context.generation.get(post_id).text, "опубликованный текст"
        )

    def test_published_status_without_publication_cannot_be_edited(self):
        post_id, _ = self.add_post("опубликовано без записи", status="published")

        with self.assertRaises(ValueError):
            self.context.generation.update_text(post_id, "нельзя менять")

        self.assertEqual(
            self.context.generation.get(post_id).text, "опубликовано без записи"
        )

    def test_duplicate_as_draft_creates_independent_copy_with_trend(self):
        original_id, trend_id = self.add_post(
            "исходная идея", status="saved", source="ai"
        )

        copy = self.context.generation.duplicate_as_draft(original_id)

        self.assertNotEqual(copy.id, original_id)
        self.assertEqual(copy.text, "исходная идея")
        self.assertEqual(copy.status, "draft")
        self.assertEqual(copy.trend_post_id, trend_id)
        self.assertTrue(copy.generation_key.startswith("copy-"))
        self.context.generation.update_text(copy.id, "изменённая копия")
        self.assertEqual(
            self.context.generation.get(original_id).text, "исходная идея"
        )
        self.assertEqual(len(self.context.generation.library()), 2)

    def test_duplicate_as_draft_without_trend_keeps_missing_trend(self):
        original_id, _ = self.add_post(
            "идея без тренда", status="draft", with_trend=False
        )

        copy = self.context.generation.duplicate_as_draft(original_id)

        self.assertEqual(copy.status, "draft")
        self.assertIsNone(copy.trend_post_id)

    def test_delete_allowed_statuses_removes_ideas(self):
        ids = [self.add_post(f"идея {status}", status=status)[0] for status in sorted(DELETABLE_STATUSES)]

        for post_id in ids:
            self.context.generation.delete(post_id)

        for post_id in ids:
            self.assertIsNone(self.context.generation.get(post_id))
        self.assertEqual(self.context.generation.library(), [])

    def test_delete_protected_statuses_is_rejected(self):
        protected = [
            status for status in VARIANT_STATUS_LABELS if status not in DELETABLE_STATUSES
        ]
        for status in protected:
            post_id, _ = self.add_post(f"защищённая идея {status}", status=status)
            with self.subTest(status=status):
                with self.assertRaises(ValueError):
                    self.context.generation.delete(post_id)
                self.assertIsNotNone(self.context.generation.get(post_id))

    def test_delete_keeps_linked_publication_and_trend(self):
        post_id, trend_id = self.add_post(
            "удаляемый черновик",
            status="draft",
            publication_status="published",
            permalink="https://www.threads.net/@user/post/keep",
        )
        with self.context.db.session() as session:
            publication = session.scalars(
                select(Publication).where(Publication.generated_post_id == post_id)
            ).first()
            publication_id = publication.id
            publication_status = publication.status
            publication_text = publication.text

        self.context.generation.delete(post_id)

        with self.context.db.session() as session:
            self.assertIsNone(session.get(GeneratedPost, post_id))
            self.assertIsNotNone(session.get(TrendPost, trend_id))
            stored_publication = session.get(Publication, publication_id)
            self.assertIsNotNone(stored_publication)
            self.assertIsNone(stored_publication.generated_post_id)
            self.assertEqual(stored_publication.status, publication_status)
            self.assertEqual(stored_publication.text, publication_text)


@unittest.skipIf(QApplication is None, "PySide6 is not installed")
class LibraryPageTests(LibraryFixture):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        super().setUp()
        from threads_trend_hunter.ui.main_window import MainWindow
        from threads_trend_hunter.ui.pages.library import LibraryPage
        from threads_trend_hunter.ui.widgets import AppSignals

        self.MainWindow = MainWindow
        self.signals = AppSignals()
        self.page = LibraryPage(self.context, self.signals)

    def test_page_navigates_to_source_trend(self):
        _, trend_id = self.add_post("идея с трендом")
        self.page.refresh()
        cards = [
            self.page.list_layout.itemAt(i).widget()
            for i in range(self.page.list_layout.count())
        ]
        buttons = [
            button
            for card in cards
            if card is not None
            for button in card.findChildren(QPushButton)
            if button.text() == "К тренду"
        ]
        self.assertEqual(len(buttons), 1)
        received: list[int] = []
        self.signals.open_generator.connect(received.append)

        buttons[0].click()

        self.assertEqual(received, [trend_id])

    def test_page_handles_idea_without_source_trend(self):
        self.add_post("идея без тренда", with_trend=False)

        self.page.refresh()

        texts = [
            label.text()
            for label in self.page.findChildren(QLabel)
            if label.text()
        ]
        self.assertIn("Исходный тренд недоступен", texts)
        self.assertIn("идея без тренда", texts)

    def test_page_shows_threads_button_only_for_real_published_url(self):
        self.add_post(
            "реальная публикация",
            status="published",
            publication_status="published",
            permalink="https://www.threads.net/@user/post/real",
        )
        self.add_post(
            "демо-публикация",
            status="published",
            publication_status="published",
            permalink="https://www.threads.net/@demo/post/demo",
            publication_source="demo",
        )
        self.add_post(
            "без ссылки",
            status="published",
            publication_status="published",
        )

        self.page.refresh()

        opens = [
            button.text()
            for button in self.page.findChildren(QPushButton)
            if button.text() == "Открыть в Threads"
        ]
        self.assertEqual(len(opens), 1)

    def test_page_renders_every_status(self):
        for status in VARIANT_STATUS_LABELS:
            self.add_post(f"идея {status}", status=status)

        self.page.refresh()

        self.assertEqual(self.page.list_layout.count(), len(VARIANT_STATUS_LABELS))
        self.assertIn("Всего: 11", self.page.summary_label.text())

    def test_page_search_and_filters(self):
        self.add_post("уникальныймаркер", status="saved", source="ai")
        self.add_post("другой текст", status="draft", source="heuristic")
        self.page.refresh()
        self.assertEqual(self.page.list_layout.count(), 2)

        self.page.search.setText("уникальныймаркер")
        self.page.refresh()
        self.assertEqual(self.page.list_layout.count(), 1)

        self.page.search.clear()
        self.page.status.setCurrentIndex(self.page.status.findData("draft"))
        self.page.refresh()
        self.assertEqual(self.page.list_layout.count(), 1)

        self.page.status.setCurrentIndex(self.page.status.findData("all"))
        self.page.source_filter.setCurrentIndex(
            self.page.source_filter.findData("heuristic")
        )
        self.page.refresh()
        self.assertEqual(self.page.list_layout.count(), 1)

    def test_navigation_to_library_refreshes_page(self):
        self.add_post("идея при открытии")
        window = self.MainWindow(self.context)
        try:
            window.navigate("library")

            self.assertIn("Всего: 1", window.pages["library"].summary_label.text())
        finally:
            window.close()

    def test_page_refreshes_when_data_changed(self):
        window = self.MainWindow(self.context)
        try:
            window.navigate("library")
            library = window.pages["library"]
            self.assertIn("Всего: 0", library.summary_label.text())

            self.add_post("новая идея")

            window._data_changed()

            self.assertIn("Всего: 1", library.summary_label.text())
            texts = [label.text() for label in library.findChildren(QLabel)]
            self.assertIn("новая идея", texts)
        finally:
            window.close()

    def _buttons_with_text(self, text: str) -> list[QPushButton]:
        return [
            button
            for button in self.page.findChildren(QPushButton)
            if button.text() == text
        ]

    def test_page_edits_draft_and_refreshes_library(self):
        post_id, _ = self.add_post("старый текст", status="draft")
        self.page.refresh()
        changed: list[bool] = []
        self.signals.data_changed.connect(lambda: changed.append(True))

        class _Dialog:
            class DialogCode:
                Accepted = 1

            def __init__(self, *_args, **_kwargs):
                pass

            def exec(self):
                return self.DialogCode.Accepted

            def text(self):
                return "обновлённый через библиотеку"

        with patch(
            "threads_trend_hunter.ui.pages.library.EditTextDialog", _Dialog
        ):
            self._buttons_with_text("Редактировать")[0].click()

        self.assertEqual(
            self.context.generation.get(post_id).text,
            "обновлённый через библиотеку",
        )
        texts = [label.text() for label in self.page.findChildren(QLabel)]
        self.assertIn("обновлённый через библиотеку", texts)
        self.assertEqual(changed, [True])

    def test_page_published_edit_button_is_disabled(self):
        self.add_post(
            "опубликованная идея",
            status="published",
            publication_status="published",
        )
        self.page.refresh()

        buttons = self._buttons_with_text("Редактировать")
        self.assertEqual(len(buttons), 1)
        self.assertFalse(buttons[0].isEnabled())

    def test_page_duplicates_idea_and_refreshes(self):
        original_id, trend_id = self.add_post("идея для копии", status="saved")
        self.page.refresh()

        self._buttons_with_text("Дублировать")[0].click()

        items = self.context.generation.library()
        self.assertEqual(len(items), 2)
        copy = next(item for item in items if item.id != original_id)
        self.assertEqual(copy.status, "draft")
        self.assertEqual(copy.trend_post_id, trend_id)
        self.assertEqual(self.page.list_layout.count(), 2)
        self.assertIn("Всего: 2", self.page.summary_label.text())

    def test_page_delete_requires_confirmation_and_refreshes(self):
        post_id, _ = self.add_post("черновик для удаления", status="draft")
        self.page.refresh()
        self.assertEqual(self.page.list_layout.count(), 1)

        with patch(
            "threads_trend_hunter.ui.pages.library.QMessageBox.question",
            return_value=QMessageBox.StandardButton.No,
        ):
            self._buttons_with_text("Удалить")[0].click()
        self.assertIsNotNone(self.context.generation.get(post_id))
        self.assertEqual(self.page.list_layout.count(), 1)

        with patch(
            "threads_trend_hunter.ui.pages.library.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self._buttons_with_text("Удалить")[0].click()
        self.assertIsNone(self.context.generation.get(post_id))
        self.assertEqual(self.context.generation.library(), [])
        self.assertIn("Всего: 0", self.page.summary_label.text())

    def test_page_shows_delete_only_for_safe_statuses(self):
        for status in VARIANT_STATUS_LABELS:
            self.add_post(f"идея {status}", status=status)
        self.page.refresh()

        expected = sum(1 for status in VARIANT_STATUS_LABELS if status in DELETABLE_STATUSES)
        self.assertEqual(len(self._buttons_with_text("Удалить")), expected)


if __name__ == "__main__":
    unittest.main()