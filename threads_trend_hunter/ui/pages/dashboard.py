"""Dashboard: account pulse, top trends, queue and results."""

from __future__ import annotations

import html

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...services.generation import VARIANT_STATUS_LABELS
from ...services.publishing import PUBLICATION_STATUS_LABELS
from ...services.scoring import TOPIC_LABELS
from ...utils import format_age, format_count, local_str
from ..widgets import (
    Badge,
    BasePage,
    Card,
    DemoBanner,
    EmptyState,
    PageHeader,
    ScoreRing,
    SectionHeader,
    clear_layout,
)


class DashboardPage(BasePage):
    def __init__(self, context, signals, parent=None) -> None:
        super().__init__(context, signals, parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        root.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(30, 26, 30, 34)
        layout.setSpacing(18)

        header = PageHeader(
            "Dashboard",
            "Пульс аккаунта, свежие тренды и то, что уже готово к публикации.",
        )
        self.collect_button = QPushButton("Собрать тренды")
        self.collect_button.setObjectName("primary")
        self.collect_button.clicked.connect(self._collect)
        header.add_action(self.collect_button)
        self.analyze_button = QPushButton("AI-анализ аккаунта")
        self.analyze_button.clicked.connect(self._analyze)
        header.add_action(self.analyze_button)
        layout.addWidget(header)

        self.demo_banner = DemoBanner(
            "Демо-режим: данные и публикации синтетические. Подключите Threads API "
            "в настройках, чтобы работать с реальным аккаунтом."
        )
        layout.addWidget(self.demo_banner)

        stats = QHBoxLayout()
        stats.setSpacing(12)
        self.followers_card = self._stat("Подписчики", "—", "Threads")
        self.trends_card = self._stat("Трендов найдено", "—", "за 30 дней", "sage")
        self.ideas_card = self._stat("Идей сохранено", "—", "готовы к работе", "gold")
        self.queue_card = self._stat("В очереди", "—", "публикации", "accent")
        for card in (self.followers_card, self.trends_card, self.ideas_card, self.queue_card):
            stats.addWidget(card, 1)
        layout.addLayout(stats)

        columns = QHBoxLayout()
        columns.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(14)
        right = QVBoxLayout()
        right.setSpacing(14)
        columns.addLayout(left, 2)
        columns.addLayout(right, 1)

        analysis_card = Card()
        self.analysis_layout = QVBoxLayout(analysis_card)
        self.analysis_layout.setContentsMargins(18, 16, 18, 18)
        self.analysis_layout.setSpacing(10)
        left.addWidget(analysis_card)

        trends_card = Card()
        self.trends_layout = QVBoxLayout(trends_card)
        self.trends_layout.setContentsMargins(18, 16, 18, 18)
        self.trends_layout.setSpacing(8)
        left.addWidget(trends_card)
        left.addStretch()

        upcoming_card = Card()
        self.upcoming_layout = QVBoxLayout(upcoming_card)
        self.upcoming_layout.setContentsMargins(18, 16, 18, 18)
        self.upcoming_layout.setSpacing(8)
        right.addWidget(upcoming_card)

        recent_card = Card()
        self.recent_layout = QVBoxLayout(recent_card)
        self.recent_layout.setContentsMargins(18, 16, 18, 18)
        self.recent_layout.setSpacing(8)
        right.addWidget(recent_card)
        right.addStretch()

        layout.addLayout(columns, 1)

    def _stat(self, title: str, value: str, hint: str, tone: str = "accent"):
        from ..widgets import StatCard

        return StatCard(title, value, hint, accent=tone)

    # ------------------------------------------------------------------ data
    def refresh(self) -> None:
        try:
            data = self.context.analytics.dashboard()
        except Exception as exc:  # noqa: BLE001
            self.notify(f"Не удалось обновить обзор: {exc}", "danger")
            return
        self.demo_banner.setVisible(data["demo_mode"])
        followers = data["followers"]
        self.followers_card.set_value(
            format_count(followers) if followers is not None else "—",
            "Подключён" if data["account"] else "Нет аккаунта",
        )
        self.trends_card.set_value(
            str(data["trends"].get("total", 0)),
            f"{data['trends'].get('hot', 0)} перспективных · {data['trends'].get('saved', 0)} сохранено",
        )
        self.ideas_card.set_value(
            str(data["ideas"].get("saved", 0)),
            f"{data['ideas'].get('total', 0)} сгенерировано всего",
        )
        self.queue_card.set_value(
            str(data["scheduled"]),
            f"{data['publications'].get('published', 0)} опубликовано",
        )
        self._render_analysis(data)
        self._render_trends(data["top"])
        self._render_upcoming(data["upcoming"])
        self._render_recent(data["recent"])

    def _render_analysis(self, data: dict) -> None:
        clear_layout(self.analysis_layout)
        analysis = data["analysis"]
        header = SectionHeader("Фокус аккаунта", "Что AI видит в вашем контенте")
        edit = QPushButton("Обновить анализ")
        edit.setObjectName("ghost")
        edit.clicked.connect(self._analyze)
        header.actions.addWidget(edit)
        self.analysis_layout.addWidget(header)
        if analysis is None:
            self.analysis_layout.addWidget(
                EmptyState(
                    "Анализ ещё не готов",
                    "Добавьте посты аккаунта и запустите AI-анализ: он определит темы, "
                    "аудиторию и работающие форматы.",
                )
            )
            return
        summary = QLabel(analysis.summary or "Краткий вывод пока не сформирован.")
        summary.setWordWrap(True)
        summary.setStyleSheet("font-size:14px;line-height:1.45;")
        self.analysis_layout.addWidget(summary)
        topics_row = QHBoxLayout()
        topics_row.setSpacing(5)
        for topic in (analysis.topics or [])[:7]:
            topics_row.addWidget(Badge(str(topic), "accent"))
        topics_row.addStretch()
        self.analysis_layout.addLayout(topics_row)
        details = QHBoxLayout()
        details.setSpacing(18)
        audience = _detail_block("Аудитория", analysis.audience or "—")
        tone = _detail_block("Тон", analysis.tone or "—")
        details.addWidget(audience, 1)
        details.addWidget(tone, 1)
        self.analysis_layout.addLayout(details)
        source = "AI" if analysis.source == "ai" else "локальная эвристика"
        meta = QLabel(
            f"{source} · {local_str(analysis.created_at)} · модель {analysis.model or '—'}"
        )
        meta.setObjectName("small")
        self.analysis_layout.addWidget(meta)

    def _render_trends(self, trends) -> None:
        clear_layout(self.trends_layout)
        header = SectionHeader("Топ трендов", "Самые перспективные публикации сейчас")
        open_button = QPushButton("Trend Hunter")
        open_button.setObjectName("ghost")
        open_button.clicked.connect(lambda: self.signals.navigate.emit("trends"))
        header.actions.addWidget(open_button)
        self.trends_layout.addWidget(header)
        if not trends:
            self.trends_layout.addWidget(EmptyState("Пока пусто", "Запустите сбор трендов."))
            return
        for trend in trends:
            row = QFrame()
            row.setObjectName("softCard")
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(12, 10, 10, 10)
            row_layout.setSpacing(11)
            ring = ScoreRing(trend.trend_score)
            ring.setFixedSize(52, 52)
            row_layout.addWidget(ring)
            text_col = QVBoxLayout()
            text_col.setSpacing(3)
            meta = QLabel(
                f"@{trend.author_username} · {format_age(trend.published_at)} · "
                f"{TOPIC_LABELS.get(trend.topic, trend.topic)}"
            )
            meta.setObjectName("small")
            text_col.addWidget(meta)
            text = QLabel(_elide(trend.text, 190))
            text.setWordWrap(True)
            text_col.addWidget(text)
            row_layout.addLayout(text_col, 1)
            generate = QPushButton("3 варианта")
            generate.setObjectName("secondary")
            generate.clicked.connect(lambda _=False, tid=trend.id: self.signals.open_generator.emit(tid))
            row_layout.addWidget(generate)
            self.trends_layout.addWidget(row)

    def _render_upcoming(self, publications) -> None:
        clear_layout(self.upcoming_layout)
        header = SectionHeader("Ближайшие публикации")
        open_button = QPushButton("Календарь")
        open_button.setObjectName("ghost")
        open_button.clicked.connect(lambda: self.signals.navigate.emit("publishing"))
        header.actions.addWidget(open_button)
        self.upcoming_layout.addWidget(header)
        if not publications:
            self.upcoming_layout.addWidget(
                EmptyState("Очередь пуста", "Выберите идею в генераторе и поставьте её в расписание.")
            )
            return
        for publication in publications:
            block = QFrame()
            block.setObjectName("softCard")
            block_layout = QVBoxLayout(block)
            block_layout.setContentsMargins(11, 9, 11, 9)
            block_layout.setSpacing(4)
            top = QHBoxLayout()
            when = QLabel(local_str(publication.scheduled_at))
            when.setObjectName("small")
            top.addWidget(when)
            top.addStretch()
            tone = (
                "gold"
                if publication.status in {"awaiting_approval", "uncertain"}
                else "accent"
            )
            top.addWidget(Badge(PUBLICATION_STATUS_LABELS.get(publication.status, publication.status), tone))
            block_layout.addLayout(top)
            text = QLabel(_elide(publication.text, 150))
            text.setWordWrap(True)
            block_layout.addWidget(text)
            self.upcoming_layout.addWidget(block)

    def _render_recent(self, publications) -> None:
        clear_layout(self.recent_layout)
        header = SectionHeader("Последние результаты")
        open_button = QPushButton("Аналитика")
        open_button.setObjectName("ghost")
        open_button.clicked.connect(lambda: self.signals.navigate.emit("analytics"))
        header.actions.addWidget(open_button)
        self.recent_layout.addWidget(header)
        if not publications:
            self.recent_layout.addWidget(
                EmptyState("Ещё нет публикаций", "Результаты появятся после первых постов.")
            )
            return
        for publication in publications:
            block = QVBoxLayout()
            block.setSpacing(2)
            text = QLabel(_elide(publication.text, 120))
            text.setWordWrap(True)
            block.addWidget(text)
            meta = QLabel(
                f"{local_str(publication.published_at, '%d.%m %H:%M')} · "
                f"{PUBLICATION_STATUS_LABELS.get(publication.status, publication.status)}"
            )
            meta.setObjectName("small")
            block.addWidget(meta)
            self.recent_layout.addLayout(block)

    # ---------------------------------------------------------------- actions
    def _collect(self) -> None:
        self.collect_button.setEnabled(False)
        self.collect_button.setText("Собираю…")
        self.notify("Собираю публикации по ключевым словам…")

        def done(result) -> None:
            self.collect_button.setEnabled(True)
            self.collect_button.setText("Собрать тренды")
            self.notify(
                f"Готово: {result.fetched} найдено, {result.inserted} новых.",
                "success",
            )
            self.refresh()
            self.signals.data_changed.emit()

        def failed(message: str) -> None:
            self.collect_button.setEnabled(True)
            self.collect_button.setText("Собрать тренды")
            self.notify("Сбор не удался", "danger")
            self.show_error(message, "Сбор трендов")

        self.run_task(self.context.trends.collect, done, on_error=failed)

    def _analyze(self) -> None:
        self.analyze_button.setEnabled(False)
        self.analyze_button.setText("Анализирую…")

        def done(_analysis) -> None:
            self.analyze_button.setEnabled(True)
            self.analyze_button.setText("AI-анализ аккаунта")
            self.notify("Анализ аккаунта обновлён.", "success")
            self.refresh()
            self.signals.data_changed.emit()

        def failed(message: str) -> None:
            self.analyze_button.setEnabled(True)
            self.analyze_button.setText("AI-анализ аккаунта")
            self.show_error(message, "AI-анализ")

        self.run_task(
            lambda: self.context.accounts.analyze_account(self.context.ai),
            done,
            on_error=failed,
        )


def _detail_block(label: str, value: str) -> QWidget:
    widget = QWidget()
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(2)
    title = QLabel(label.upper())
    title.setObjectName("small")
    title.setStyleSheet("letter-spacing:1px;font-weight:700;")
    layout.addWidget(title)
    text = QLabel(value)
    text.setObjectName("muted")
    text.setWordWrap(True)
    layout.addWidget(text)
    return widget


def _elide(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
