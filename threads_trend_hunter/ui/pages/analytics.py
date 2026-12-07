"""Analytics page: performance, topics, formats and best time."""

from __future__ import annotations

import csv
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...services.scoring import TOPIC_LABELS
from ...utils import format_count, local_str
from ..widgets import (
    BarList,
    BasePage,
    Card,
    EmptyState,
    PageHeader,
    SectionHeader,
    StatCard,
)


class AnalyticsPage(BasePage):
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
        layout.setSpacing(16)

        header = PageHeader(
            "Analytics",
            "Что реально работает: темы, форматы, время и вовлечённость ваших публикаций.",
        )
        self.period = QComboBox()
        self.period.addItem("7 дней", 7)
        self.period.addItem("30 дней", 30)
        self.period.addItem("90 дней", 90)
        self.period.addItem("Год", 365)
        self.period.setCurrentIndex(1)
        self.period.currentIndexChanged.connect(lambda _: self.refresh())
        header.add_action(self.period)
        refresh = QPushButton("Обновить")
        refresh.clicked.connect(self.refresh)
        header.add_action(refresh)
        export = QPushButton("Экспорт CSV")
        export.setObjectName("secondary")
        export.clicked.connect(self._export)
        header.add_action(export)
        layout.addWidget(header)

        stats = QHBoxLayout()
        stats.setSpacing(11)
        self.posts_card = StatCard("Постов", "—", "за период", accent="accent")
        self.views_card = StatCard("Просмотры", "—", "суммарно", accent="blue")
        self.engagement_card = StatCard("Вовлечение", "—", "лайки + ответы + репосты", accent="sage")
        self.avg_card = StatCard("Среднее", "—", "на пост", accent="gold")
        self.er_card = StatCard("Engagement rate", "—", "к просмотрам", accent="accent")
        for card in (
            self.posts_card,
            self.views_card,
            self.engagement_card,
            self.avg_card,
            self.er_card,
        ):
            stats.addWidget(card, 1)
        layout.addLayout(stats)

        charts = QHBoxLayout()
        charts.setSpacing(14)
        topic_card = Card()
        topic_layout = QVBoxLayout(topic_card)
        topic_layout.setContentsMargins(18, 15, 18, 15)
        topic_layout.addWidget(SectionHeader("Темы", "Средняя вовлечённость на пост"))
        self.topic_chart = BarList()
        topic_layout.addWidget(self.topic_chart)
        charts.addWidget(topic_card, 1)

        format_card = Card()
        format_layout = QVBoxLayout(format_card)
        format_layout.setContentsMargins(18, 15, 18, 15)
        format_layout.addWidget(SectionHeader("Форматы", "Что откликается лучше"))
        self.format_chart = BarList()
        format_layout.addWidget(self.format_chart)
        charts.addWidget(format_card, 1)
        layout.addLayout(charts)

        lower = QHBoxLayout()
        lower.setSpacing(14)
        time_card = Card()
        time_layout = QVBoxLayout(time_card)
        time_layout.setContentsMargins(18, 15, 18, 15)
        time_layout.setSpacing(6)
        time_layout.addWidget(SectionHeader("Лучшее время", "По локальному времени"))
        self.time_value = QLabel("—")
        self.time_value.setStyleSheet("font-size:26px;font-weight:800;color:#fbf8f2;")
        time_layout.addWidget(self.time_value)
        self.time_hint = QLabel("Недостаточно данных для расчёта.")
        self.time_hint.setObjectName("muted")
        self.time_hint.setWordWrap(True)
        time_layout.addWidget(self.time_hint)
        lower.addWidget(time_card, 1)

        analysis_card = Card(accent=True)
        analysis_layout = QVBoxLayout(analysis_card)
        analysis_layout.setContentsMargins(18, 15, 18, 15)
        analysis_layout.setSpacing(6)
        analysis_layout.addWidget(SectionHeader("Вывод AI", "Аккаунт и работающие темы"))
        self.analysis_text = QLabel("—")
        self.analysis_text.setWordWrap(True)
        self.analysis_text.setObjectName("muted")
        analysis_layout.addWidget(self.analysis_text)
        lower.addWidget(analysis_card, 2)
        layout.addLayout(lower)

        top_card = Card()
        top_layout = QVBoxLayout(top_card)
        top_layout.setContentsMargins(18, 15, 18, 15)
        top_layout.setSpacing(8)
        top_layout.addWidget(SectionHeader("Лучшие посты", "Отсортированы по вовлечённости"))
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["ДАТА", "ТЕКСТ", "ТЕМА", "ФОРМАТ", "ПРОСМОТРЫ", "РЕАКЦИИ", "ER"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.setShowGrid(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        header_view = self.table.horizontalHeader()
        for index in (0, 2, 3, 4, 5, 6):
            header_view.setSectionResizeMode(index, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        top_layout.addWidget(self.table)
        self.empty = EmptyState(
            "Пока нет статистики",
            "Опубликуйте посты и синхронизируйте аккаунт: метрики появятся здесь.",
        )
        self.empty.setVisible(False)
        top_layout.addWidget(self.empty)
        layout.addWidget(top_card)
        layout.addStretch()

    def refresh(self) -> None:
        days = int(self.period.currentData() or 30)
        try:
            data = self.context.analytics.overview(days)
        except Exception as exc:  # noqa: BLE001
            self.notify(f"Не удалось рассчитать аналитику: {exc}", "danger")
            return
        summary = data["summary"]
        delta = data["delta"]
        self.posts_card.set_value(str(summary["posts"]), _delta_hint(delta.get("posts")))
        self.views_card.set_value(format_count(summary["views"]), _delta_hint(delta.get("views")))
        self.engagement_card.set_value(
            format_count(summary["engagement"]), _delta_hint(delta.get("engagement"))
        )
        self.avg_card.set_value(str(summary["avg_engagement"]), "вовлечение на пост")
        self.er_card.set_value(
            f"{summary['engagement_rate']:.1f}%", "если доступны просмотры"
        )
        self.topic_chart.set_rows(data["by_topic"])
        self.format_chart.set_rows(data["by_format"])
        best = data.get("best_time") or {}
        if best:
            self.time_value.setText(f"{best['weekday']}, {best['hour']:02d}:00")
            self.time_hint.setText(
                f"Среднее вовлечение {best['avg_engagement']} на {best['sample']} постах. "
                "Время пересчитано в локальный часовой пояс."
            )
        else:
            self.time_value.setText("—")
            self.time_hint.setText("Недостаточно данных для расчёта.")
        analysis = self.context.accounts.latest_analysis()
        if analysis:
            self.analysis_text.setText(analysis.summary or analysis.tone or "—")
        else:
            self.analysis_text.setText("Запустите AI-анализ аккаунта на Dashboard.")
        self._fill_table(data["top_posts"])

    def _fill_table(self, posts) -> None:
        self.table.setRowCount(0)
        self.empty.setVisible(not posts)
        self.table.setVisible(bool(posts))
        for row, post in enumerate(posts):
            self.table.insertRow(row)
            self.table.setItem(
                row, 0, QTableWidgetItem(local_str(post.published_at, "%d.%m.%y"))
            )
            text = QTableWidgetItem(" ".join((post.text or "").split()))
            text.setToolTip(post.text or "")
            self.table.setItem(row, 1, text)
            self.table.setItem(
                row, 2, QTableWidgetItem(TOPIC_LABELS.get(post.topic, post.topic or "—"))
            )
            self.table.setItem(row, 3, QTableWidgetItem(post.format or "—"))
            self.table.setItem(row, 4, QTableWidgetItem(format_count(post.views)))
            engagement = (post.likes or 0) + (post.replies or 0) * 2 + (post.reposts or 0) * 3
            self.table.setItem(row, 5, QTableWidgetItem(format_count(engagement)))
            er = (
                f"{engagement / post.views * 100:.1f}%"
                if post.views
                else "—"
            )
            self.table.setItem(row, 6, QTableWidgetItem(er))

    def _export(self) -> None:
        days = int(self.period.currentData() or 30)
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Экспорт аналитики",
            str(Path.home() / "threads_analytics.csv"),
            "CSV (*.csv)",
        )
        if not path:
            return
        rows = self.context.analytics.export_rows(days)
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.DictWriter(
                    handle,
                    fieldnames=["date", "text", "topic", "format", "views", "likes", "replies", "reposts"],
                )
                writer.writeheader()
                writer.writerows(rows)
            self.notify(f"Экспортировано строк: {len(rows)}.", "success")
        except OSError as exc:
            self.show_error(str(exc), "Экспорт")


def _delta_hint(value: float | None) -> str:
    if value is None:
        return "нет сравнения"
    arrow = "↑" if value >= 0 else "↓"
    return f"{arrow} {abs(value):.1f}% к прошлому периоду"
