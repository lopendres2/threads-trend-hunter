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
    DemoBanner,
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

        self.demo_banner = DemoBanner(
            "Демо-режим: найденные тренды, идеи и результаты публикаций "
            "синтетические. Подключите Threads API в настройках, чтобы видеть "
            "реальные данные."
        )
        self.demo_banner.setVisible(False)
        layout.addWidget(self.demo_banner)

        trend_card = Card(accent=True)
        trend_layout = QVBoxLayout(trend_card)
        trend_layout.setContentsMargins(18, 15, 18, 15)
        trend_layout.setSpacing(10)
        trend_layout.addWidget(
            SectionHeader(
                "Эффективность трендов",
                "Найденный тренд → сгенерированная идея → опубликованный пост",
            )
        )
        trend_stats = QHBoxLayout()
        trend_stats.setSpacing(11)
        self.found_card = StatCard(
            "Трендов найдено", "—", "за период", accent="sage"
        )
        self.ideas_generated_card = StatCard(
            "Идей создано", "—", "за период", accent="gold"
        )
        self.published_card = StatCard(
            "Опубликовано", "—", "постов из идей", accent="accent"
        )
        self.trend_views_card = StatCard(
            "Просмотры", "—", "по публикациям", accent="blue"
        )
        self.trend_interactions_card = StatCard(
            "Вовлечение", "—", "лайки, ответы, репосты, цитаты", accent="sage"
        )
        for card in (
            self.found_card,
            self.ideas_generated_card,
            self.published_card,
            self.trend_views_card,
            self.trend_interactions_card,
        ):
            trend_stats.addWidget(card, 1)
        trend_layout.addLayout(trend_stats)
        self.trend_conversion = QLabel("—")
        self.trend_conversion.setObjectName("muted")
        self.trend_conversion.setWordWrap(True)
        trend_layout.addWidget(self.trend_conversion)

        trend_charts = QHBoxLayout()
        trend_charts.setSpacing(14)
        trend_topic_card = Card()
        trend_topic_layout = QVBoxLayout(trend_topic_card)
        trend_topic_layout.setContentsMargins(16, 13, 16, 13)
        trend_topic_layout.addWidget(
            SectionHeader(
                "Темы публикаций",
                "Среднее вовлечение по постам с метриками",
            )
        )
        self.trend_topic_chart = BarList()
        trend_topic_layout.addWidget(self.trend_topic_chart)
        trend_charts.addWidget(trend_topic_card, 1)

        trend_format_card = Card()
        trend_format_layout = QVBoxLayout(trend_format_card)
        trend_format_layout.setContentsMargins(16, 13, 16, 13)
        trend_format_layout.addWidget(
            SectionHeader(
                "Форматы публикаций",
                "Что лучше сработало у опубликованных идей",
            )
        )
        self.trend_format_chart = BarList()
        trend_format_layout.addWidget(self.trend_format_chart)
        trend_charts.addWidget(trend_format_card, 1)
        trend_layout.addLayout(trend_charts)

        trend_layout.addWidget(
            SectionHeader(
                "Топ трендов по результатам",
                "Учитываются только опубликованные посты за выбранный период",
            )
        )
        self.trend_table = QTableWidget(0, 6)
        self.trend_table.setHorizontalHeaderLabels(
            ["ТРЕНД", "ТЕМА", "ИДЕИ", "ПУБЛИКАЦИИ", "ПРОСМОТРЫ", "ВОВЛЕЧЕНИЕ"]
        )
        self.trend_table.verticalHeader().setVisible(False)
        self.trend_table.verticalHeader().setDefaultSectionSize(42)
        self.trend_table.setShowGrid(False)
        self.trend_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.trend_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        trend_header = self.trend_table.horizontalHeader()
        for index in (1, 2, 3, 4, 5):
            trend_header.setSectionResizeMode(
                index, QHeaderView.ResizeMode.ResizeToContents
            )
        trend_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        trend_layout.addWidget(self.trend_table)
        self.trend_empty = EmptyState(
            "Пока нет публикаций из трендов",
            "Сгенерируйте идею из тренда и опубликуйте её: здесь появится "
            "связка тренд → идея → результат.",
        )
        self.trend_empty.setVisible(False)
        trend_layout.addWidget(self.trend_empty)
        layout.addWidget(trend_card)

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
            trend_data = self.context.analytics.trend_effectiveness(days)
        except Exception as exc:  # noqa: BLE001
            self.notify(f"Не удалось рассчитать аналитику: {exc}", "danger")
            return
        self.demo_banner.setVisible(bool(trend_data.get("demo_mode")))
        self._render_trends(trend_data)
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
        account = data.get("account")
        analysis = self.context.accounts.latest_analysis(
            account.id if account is not None else None
        )
        if analysis:
            self.analysis_text.setText(analysis.summary or analysis.tone or "—")
        else:
            self.analysis_text.setText("Запустите AI-анализ аккаунта на Dashboard.")
        self._fill_table(data["top_posts"])

    def _render_trends(self, data: dict) -> None:
        summary = data["summary"]
        conversion = data["conversion"]
        self.found_card.set_value(
            str(summary["trends_found"]),
            f"с идеями: {conversion['trends_with_ideas']} · "
            f"с публикациями: {conversion['trends_with_publications']}",
        )
        self.ideas_generated_card.set_value(
            str(summary["ideas_generated"]),
            "тренд → идея: "
            f"{_pct_text(conversion.get('trend_to_idea'))}",
        )
        self.published_card.set_value(
            str(summary["posts_published"]),
            "идея → публикация: "
            f"{_pct_text(conversion.get('idea_to_publication'))}",
        )
        self.trend_views_card.set_value(
            _metric_value(summary.get("views")),
            _metrics_hint(summary, "views", summary["posts_published"]),
        )
        self.trend_interactions_card.set_value(
            _metric_value(summary.get("interactions")),
            _metrics_hint(
                summary, "interactions", summary["posts_published"]
            ),
        )
        self.trend_conversion.setText(
            "Конверсия за период: тренд → идея "
            f"{_pct_text(conversion.get('trend_to_idea'))} · "
            "идея → публикация "
            f"{_pct_text(conversion.get('idea_to_publication'))} · "
            "тренд → публикация "
            f"{_pct_text(conversion.get('trend_to_publication'))}. "
            f"Опубликовано идей: {conversion['ideas_with_publications']} из "
            f"{summary['ideas_generated']}."
        )

        topic_rows = [
            {
                "label": TOPIC_LABELS.get(row["label"], row["label"]),
                "avg_interactions": row["avg_interactions"],
            }
            for row in data.get("topics", [])
            if row.get("avg_interactions") is not None
        ]
        self.trend_topic_chart.set_rows(
            topic_rows, value_key="avg_interactions", label_key="label"
        )
        format_rows = [
            {
                "label": row["label"],
                "avg_interactions": row["avg_interactions"],
            }
            for row in data.get("formats", [])
            if row.get("avg_interactions") is not None
        ]
        self.trend_format_chart.set_rows(
            format_rows, value_key="avg_interactions", label_key="label"
        )
        self._fill_trend_table(data.get("top_trends", []))

    def _fill_trend_table(self, trends) -> None:
        self.trend_table.setRowCount(0)
        self.trend_empty.setVisible(not trends)
        self.trend_table.setVisible(bool(trends))
        for row, item in enumerate(trends):
            self.trend_table.insertRow(row)
            text_value = " ".join((item.get("text") or "").split())
            if item.get("is_demo"):
                text_value = f"[DEMO] {text_value}"
            text_item = QTableWidgetItem(text_value)
            text_item.setToolTip(item.get("text") or "")
            self.trend_table.setItem(row, 0, text_item)
            self.trend_table.setItem(
                row,
                1,
                QTableWidgetItem(
                    item.get("topic_label") or item.get("topic") or "—"
                ),
            )
            self.trend_table.setItem(
                row, 2, QTableWidgetItem(str(item.get("ideas", 0)))
            )
            self.trend_table.setItem(
                row,
                3,
                QTableWidgetItem(str(item.get("publications", 0))),
            )
            self.trend_table.setItem(
                row,
                4,
                QTableWidgetItem(_metric_value(item.get("views"))),
            )
            self.trend_table.setItem(
                row,
                5,
                QTableWidgetItem(
                    _metric_value(item.get("interactions"))
                ),
            )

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


def _metric_value(value) -> str:
    if value is None:
        return "—"
    return format_count(value)


def _metrics_hint(summary: dict, key: str, publications: int) -> str:
    if not publications:
        return "нет публикаций за период"
    total = summary.get("posts_with_metrics", 0)
    if key == "views":
        known = summary.get("views_posts", 0)
    else:
        known = summary.get("interactions_posts", 0)
    if summary.get(key) is None or not known:
        return "метрики недоступны"
    if known < publications or total < publications:
        return f"есть по {known} из {publications} публикаций"
    return "по всем публикациям"


def _pct_text(value: float | None) -> str:
    return "—" if value is None else f"{value:.1f}%"
