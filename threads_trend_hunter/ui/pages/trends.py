"""Trend Hunter feed with filters, metrics and generation entry points."""

from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...services.scoring import TOPIC_LABELS
from ...utils import format_age, format_count
from ..widgets import (
    Badge,
    BasePage,
    Card,
    DemoBanner,
    EmptyState,
    PageHeader,
    ScoreRing,
    clear_layout,
)

PERIODS = [
    ("За 24 часа", 24),
    ("За 7 дней", 24 * 7),
    ("За 30 дней", 24 * 30),
    ("Всё время", 0),
]


class TrendHunterPage(BasePage):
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
            "Trend Hunter",
            "Публичные публикации Threads, отфильтрованные по нише и силе вовлечения.",
        )
        self.collect_button = QPushButton("Собрать сейчас")
        self.collect_button.setObjectName("primary")
        self.collect_button.clicked.connect(self._collect)
        header.add_action(self.collect_button)
        self.body_layout.addWidget(header)

        self.demo_banner = DemoBanner(
            "Демо-режим: лента заполнена синтетическими примерами с метриками. "
            "Официальный keyword search не отдаёт публичные лайки и комментарии — "
            "при работе через API приложение честно помечает такие посты."
        )
        self.body_layout.addWidget(self.demo_banner)

        filters = Card()
        filter_outer = QVBoxLayout(filters)
        filter_outer.setContentsMargins(14, 10, 14, 10)
        filter_outer.setSpacing(7)
        filter_layout = QHBoxLayout()
        filter_layout.setSpacing(8)
        self.period = QComboBox()
        for label, value in PERIODS:
            self.period.addItem(label, value)
        self.period.setCurrentIndex(1)
        self.topic = QComboBox()
        self.topic.setMinimumWidth(150)
        self.source = QComboBox()
        self.source.addItem("Все источники", "all")
        self.source.addItem("Демо", "demo")
        self.source.addItem("Threads API", "threads_api")
        self.sort = QComboBox()
        self.sort.addItem("По силе тренда", "score")
        self.sort.addItem("По вовлечённости", "engagement")
        self.sort.addItem("По релевантности", "relevance")
        self.sort.addItem("Сначала новые", "recent")
        self.saved = QCheckBox("Только сохранённые")
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск по тексту или автору…")
        self.search.setClearButtonEnabled(True)
        self.refresh_button = QPushButton("Показать")
        self.refresh_button.setObjectName("secondary")
        self.refresh_button.clicked.connect(self.refresh)
        for label, widget in (
            ("Период", self.period),
            ("Тема", self.topic),
            ("Источник", self.source),
            ("Сортировка", self.sort),
        ):
            small = QLabel(label)
            small.setObjectName("small")
            filter_layout.addWidget(small)
            filter_layout.addWidget(widget)
        filter_layout.addStretch()
        filter_outer.addLayout(filter_layout)

        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        search_row.addWidget(self.saved)
        search_row.addWidget(self.search, 1)
        search_row.addWidget(self.refresh_button)
        filter_outer.addLayout(search_row)
        self.body_layout.addWidget(filters)

        self.summary_label = QLabel()
        self.summary_label.setObjectName("small")
        self.body_layout.addWidget(self.summary_label)

        self.feed_layout = QVBoxLayout()
        self.feed_layout.setSpacing(11)
        self.body_layout.addLayout(self.feed_layout)
        self.body_layout.addStretch()

        self.period.currentIndexChanged.connect(lambda _: self.refresh())
        self.topic.currentIndexChanged.connect(lambda _: self.refresh())
        self.source.currentIndexChanged.connect(lambda _: self.refresh())
        self.sort.currentIndexChanged.connect(lambda _: self.refresh())
        self.saved.stateChanged.connect(lambda _: self.refresh())
        self.search.returnPressed.connect(self.refresh)

    # ------------------------------------------------------------------ data
    def _load_topics(self) -> None:
        current = self.topic.currentData()
        self.topic.blockSignals(True)
        self.topic.clear()
        for topic, label in self.context.trends.topics():
            self.topic.addItem(label, topic)
        index = self.topic.findData(current)
        self.topic.setCurrentIndex(max(0, index))
        self.topic.blockSignals(False)

    def refresh(self) -> None:
        self._load_topics()
        try:
            trends = self.context.trends.list_trends(
                period_hours=self.period.currentData() or None,
                topic=self.topic.currentData() or "all",
                source=self.source.currentData() or "all",
                query=self.search.text().strip(),
                sort=self.sort.currentData() or "score",
                saved_only=self.saved.isChecked(),
                limit=100,
            )
        except Exception as exc:  # noqa: BLE001
            self.notify(f"Не удалось загрузить тренды: {exc}", "danger")
            return
        demo = self.context.settings.get_bool("demo_mode", True)
        self.demo_banner.setVisible(demo)
        self.summary_label.setText(
            f"{len(trends)} публикаций · метрики вовлечённости доступны не для всех источников"
        )
        clear_layout(self.feed_layout)
        if not trends:
            self.feed_layout.addWidget(
                EmptyState(
                    "Ничего не найдено",
                    "Измените фильтры или запустите новый сбор. В демо-режиме данные "
                    "заполняются автоматически.",
                )
            )
            return
        for trend in trends:
            self.feed_layout.addWidget(self._build_card(trend))

    def _build_card(self, trend) -> QWidget:
        card = Card()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 15, 18, 14)
        layout.setSpacing(9)

        top = QHBoxLayout()
        top.setSpacing(8)
        author = QLabel(f"@{trend.author_username or 'threads'}")
        author.setObjectName("h3")
        top.addWidget(author)
        top.addWidget(Badge("ДЕМО", "gold") if trend.is_demo else Badge("THREADS API", "blue"))
        top.addWidget(Badge(TOPIC_LABELS.get(trend.topic, trend.topic), "accent"))
        if trend.confidence == "low":
            top.addWidget(Badge("низкая уверенность", "muted"))
        top.addStretch()
        age = QLabel(format_age(trend.published_at))
        age.setObjectName("small")
        top.addWidget(age)
        ring = ScoreRing(trend.trend_score)
        top.addWidget(ring)
        layout.addLayout(top)

        text = QLabel(trend.text or "—")
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        text.setStyleSheet("font-size:14px;line-height:1.45;color:#f2eee7;")
        layout.addWidget(text)

        metrics = QHBoxLayout()
        metrics.setSpacing(14)
        for icon, name, value in (
            ("♥", "лайки", trend.likes),
            ("◌", "ответы", trend.replies),
            ("⇄", "репосты", trend.reposts),
            ("◉", "просмотры", trend.views),
        ):
            item = QLabel(f"{icon} {format_count(value)}")
            item.setObjectName("muted" if value is not None else "small")
            item.setToolTip(f"{name}: {value if value is not None else 'нет в API'}")
            metrics.addWidget(item)
        metrics.addSpacing(6)
        meta = QLabel(
            f"Релевантность {trend.relevance_score:.0f} · виральность {trend.virality_score:.0f}"
        )
        meta.setObjectName("small")
        metrics.addWidget(meta)
        metrics.addStretch()
        if not trend.has_metrics:
            note = QLabel("Метрики публичных постов официальный API не возвращает")
            note.setObjectName("small")
            metrics.addWidget(note)
        layout.addLayout(metrics)

        if trend.ai_notes:
            ai = QLabel("AI: " + trend.ai_notes)
            ai.setWordWrap(True)
            ai.setStyleSheet(
                "background:#141f1a;border:1px solid #2b4438;border-radius:9px;"
                "padding:8px 10px;color:#a7d4bd;"
            )
            layout.addWidget(ai)

        footer = QHBoxLayout()
        footer.setSpacing(7)
        open_button = QPushButton("Открыть в Threads")
        open_button.setObjectName("ghost")
        open_button.clicked.connect(
            lambda _=False, url=trend.permalink: QDesktopServices.openUrl(QUrl(url))
        )
        footer.addWidget(open_button)
        save = QPushButton("Убрать из сохранённых" if trend.is_saved else "Сохранить")
        save.setObjectName("ghost")
        save.clicked.connect(lambda _=False, tid=trend.id: self._toggle_saved(tid))
        footer.addWidget(save)
        footer.addStretch()
        if trend.source_keyword:
            kw = QLabel(f"ключ: {trend.source_keyword}")
            kw.setObjectName("small")
            footer.addWidget(kw)
        generate = QPushButton("Сгенерировать 3 варианта")
        generate.setObjectName("primary")
        generate.clicked.connect(lambda _=False, tid=trend.id: self.signals.open_generator.emit(tid))
        footer.addWidget(generate)
        layout.addLayout(footer)
        return card

    # ---------------------------------------------------------------- actions
    def _toggle_saved(self, trend_id: int) -> None:
        try:
            self.context.trends.toggle_saved(trend_id)
            self.refresh()
            self.signals.data_changed.emit()
        except Exception as exc:  # noqa: BLE001
            self.show_error(str(exc))

    def _collect(self) -> None:
        self.collect_button.setEnabled(False)
        self.collect_button.setText("Собираю…")
        self.notify("Собираю публикации через настроенный источник…")

        def done(result) -> None:
            self.collect_button.setEnabled(True)
            self.collect_button.setText("Собрать сейчас")
            self.notify(
                f"Найдено {result.fetched}, новых {result.inserted}, обновлено {result.updated}.",
                "success",
            )
            if result.errors:
                self.notify("Часть ключевых слов вернула ошибку — смотрите лог.", "warning")
            self.refresh()
            self.signals.data_changed.emit()

        def failed(message: str) -> None:
            self.collect_button.setEnabled(True)
            self.collect_button.setText("Собрать сейчас")
            self.show_error(message, "Сбор трендов")

        self.run_task(self.context.trends.collect, done, on_error=failed)
