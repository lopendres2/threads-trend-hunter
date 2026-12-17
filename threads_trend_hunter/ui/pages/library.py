"""Idea library: saved and generated variants with search and filters."""

from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...services.generation import DELETABLE_STATUSES, VARIANT_STATUS_LABELS
from ...utils import local_str
from ..dialogs import EditTextDialog
from ..widgets import Badge, BasePage, Card, EmptyState, PageHeader, clear_layout

LOCKED_EDIT_STATUSES = frozenset({"published", "publishing", "uncertain"})

STATUS_TONES = {
    "draft": "muted",
    "saved": "sage",
    "selected": "sage",
    "scheduled": "gold",
    "awaiting_approval": "gold",
    "published": "sage",
    "failed": "danger",
    "rejected": "danger",
    "uncertain": "danger",
}


class LibraryPage(BasePage):
    def __init__(self, context, signals, parent=None) -> None:
        super().__init__(context, signals, parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        root.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        self.body_layout = QVBoxLayout(body)
        self.body_layout.setContentsMargins(30, 26, 30, 34)
        self.body_layout.setSpacing(16)

        header = PageHeader(
            "Идеи",
            "Сохранённые и сгенерированные варианты постов с переходом к источнику.",
        )
        self.body_layout.addWidget(header)

        filters = Card()
        filter_layout = QHBoxLayout(filters)
        filter_layout.setContentsMargins(14, 10, 14, 10)
        filter_layout.setSpacing(8)

        self.status = QComboBox()
        self.status.addItem("Все статусы", "all")
        for status, label in VARIANT_STATUS_LABELS.items():
            self.status.addItem(label, status)

        self.source_filter = QComboBox()
        self.source_filter.addItem("Все источники", "all")
        self.source_filter.addItem("AI", "ai")
        self.source_filter.addItem("Локальные", "heuristic")

        for label, widget in (
            ("Статус", self.status),
            ("Источник", self.source_filter),
        ):
            small = QLabel(label)
            small.setObjectName("small")
            filter_layout.addWidget(small)
            filter_layout.addWidget(widget)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск по тексту идеи…")
        self.search.setClearButtonEnabled(True)
        filter_layout.addWidget(self.search, 1)

        self.refresh_button = QPushButton("Показать")
        self.refresh_button.setObjectName("secondary")
        filter_layout.addWidget(self.refresh_button)
        self.body_layout.addWidget(filters)

        self.summary_label = QLabel()
        self.summary_label.setObjectName("small")
        self.body_layout.addWidget(self.summary_label)

        self.list_layout = QVBoxLayout()
        self.list_layout.setSpacing(10)
        self.body_layout.addLayout(self.list_layout)
        self.body_layout.addStretch()

        self.search.returnPressed.connect(self.refresh)
        self.refresh_button.clicked.connect(self.refresh)
        self.status.currentIndexChanged.connect(self.refresh)
        self.source_filter.currentIndexChanged.connect(self.refresh)

    def refresh(self) -> None:
        status = self.status.currentData()
        source = self.source_filter.currentData()
        query = self.search.text().strip()
        try:
            items = self.context.generation.library(
                query=query,
                status=None if status == "all" else status,
                source=None if source == "all" else source,
            )
            counts = self.context.generation.library_counts()
        except Exception as exc:  # noqa: BLE001
            self.notify(f"Не удалось загрузить идеи: {exc}", "danger")
            return

        saved = counts.get("saved", 0) + counts.get("selected", 0)
        self.summary_label.setText(
            f"Показано: {len(items)} · Всего: {counts.get('total', 0)} · "
            f"Сохранено: {saved} · Опубликовано: {counts.get('published', 0)}"
        )

        clear_layout(self.list_layout)
        if not items:
            filtered = bool(query) or status != "all" or source != "all"
            self.list_layout.addWidget(
                EmptyState(
                    "Ничего не найдено" if filtered else "Библиотека пока пуста",
                    "Измените поиск или фильтры."
                    if filtered
                    else "Сохраняйте варианты в AI Generator — они появятся здесь.",
                )
            )
            return
        for post in items:
            self.list_layout.addWidget(self._build_card(post))

    def _build_card(self, post) -> Card:
        card = Card()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 15, 18, 15)
        layout.setSpacing(9)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(
            Badge(
                "AI" if post.source == "ai" else "ЛОКАЛЬНО",
                "sage" if post.source == "ai" else "gold",
            )
        )
        top.addStretch()
        top.addWidget(
            Badge(
                VARIANT_STATUS_LABELS.get(post.status, post.status),
                STATUS_TONES.get(post.status, "muted"),
            )
        )
        layout.addLayout(top)

        text = QLabel(post.text)
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(text)

        trend = post.trend
        publication = post.publication
        topic = ""
        if trend is not None:
            topic = trend.topic or ""
        if not topic and publication is not None:
            topic = publication.topic or ""
        topic = topic or "Без темы"
        created = post.updated_at or post.created_at
        meta = QLabel(f"{topic} · {local_str(created)}")
        meta.setObjectName("small")
        meta.setWordWrap(True)
        layout.addWidget(meta)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        copy_button = QPushButton("Копировать")
        copy_button.setObjectName("secondary")
        copy_button.clicked.connect(lambda _=False, value=post.text: self._copy(value))
        actions.addWidget(copy_button)

        edit_button = QPushButton("Редактировать")
        edit_button.setObjectName("secondary")
        edit_button.setEnabled(post.status not in LOCKED_EDIT_STATUSES)
        edit_button.clicked.connect(
            lambda _=False, idea=post: self._edit(idea)
        )
        actions.addWidget(edit_button)

        duplicate_button = QPushButton("Дублировать")
        duplicate_button.setObjectName("secondary")
        duplicate_button.clicked.connect(
            lambda _=False, idea=post: self._duplicate(idea)
        )
        actions.addWidget(duplicate_button)

        if post.status in DELETABLE_STATUSES:
            delete_button = QPushButton("Удалить")
            delete_button.setObjectName("ghost")
            delete_button.clicked.connect(
                lambda _=False, idea=post: self._delete(idea)
            )
            actions.addWidget(delete_button)

        if post.trend_post_id is not None and trend is not None:
            trend_button = QPushButton("К тренду")
            trend_button.setObjectName("secondary")
            trend_button.clicked.connect(
                lambda _=False, trend_id=post.trend_post_id: self._open_trend(trend_id)
            )
            actions.addWidget(trend_button)
        else:
            hint = QLabel("Исходный тренд недоступен")
            hint.setObjectName("small")
            actions.addWidget(hint)

        url = (
            (publication.external_permalink or "").strip()
            if publication is not None
            else ""
        )
        if (
            post.status == "published"
            and publication is not None
            and not publication.is_demo
            and url.startswith(("http://", "https://"))
        ):
            threads_button = QPushButton("Открыть в Threads")
            threads_button.setObjectName("secondary")
            threads_button.clicked.connect(
                lambda _=False, target=url: QDesktopServices.openUrl(QUrl(target))
            )
            actions.addWidget(threads_button)

        actions.addStretch()
        layout.addLayout(actions)
        return card

    def _copy(self, text: str) -> None:
        QApplication.clipboard().setText(text)
        self.notify("Текст скопирован.", "success")

    def _edit(self, post) -> None:
        if post.status in LOCKED_EDIT_STATUSES:
            self.notify("Опубликованный текст нельзя редактировать.", "warning")
            return
        dialog = EditTextDialog(post.text, "Редактировать идею", self)
        if dialog.exec() != EditTextDialog.DialogCode.Accepted:
            return
        try:
            self.context.generation.update_text(post.id, dialog.text())
            self.notify("Идея обновлена.", "success")
            self.refresh()
            self.signals.data_changed.emit()
        except Exception as exc:  # noqa: BLE001
            self.show_error(str(exc), "Сохранение")

    def _duplicate(self, post) -> None:
        try:
            self.context.generation.duplicate_as_draft(post.id)
            self.notify("Создан черновик-копия.", "success")
            self.refresh()
            self.signals.data_changed.emit()
        except Exception as exc:  # noqa: BLE001
            self.show_error(str(exc), "Дублирование")

    def _delete(self, post) -> None:
        if post.status not in DELETABLE_STATUSES:
            self.notify(
                "Удалить можно только черновик или отклонённую идею.", "warning"
            )
            return
        answer = QMessageBox.question(
            self,
            "Удалить идею?",
            "Удалить выбранную идею? Связанная публикация и исходный тренд "
            "останутся в базе.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.context.generation.delete(post.id)
            self.notify("Идея удалена.", "success")
            self.refresh()
            self.signals.data_changed.emit()
        except Exception as exc:  # noqa: BLE001
            self.show_error(str(exc), "Удаление")

    def _open_trend(self, trend_id: int) -> None:
        self.signals.open_generator.emit(trend_id)