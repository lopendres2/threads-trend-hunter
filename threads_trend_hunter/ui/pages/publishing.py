"""Publishing calendar, queue and manual approval."""

from __future__ import annotations

from datetime import datetime, time, timezone

from PySide6.QtCore import QDate, QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...services.publishing import (
    PUBLICATION_STATUS_LABELS,
    UNCERTAIN_PUBLICATION_HINT,
)
from ...utils import local_str, utcnow
from ..dialogs import EditTextDialog, ScheduleDialog, confirm_publish
from ..widgets import (
    Badge,
    BasePage,
    Card,
    DemoBanner,
    EmptyState,
    MarkedCalendar,
    PageHeader,
    StatCard,
    clear_layout,
)


class PublishingPage(BasePage):
    def __init__(self, context, signals, parent=None) -> None:
        super().__init__(context, signals, parent)
        self.date_filter: QDate | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(30, 26, 30, 30)
        root.setSpacing(15)

        header = PageHeader(
            "Publishing",
            "Календарь, очередь и ручное подтверждение. Автопубликация выключена по умолчанию.",
        )
        refresh = QPushButton("Обновить")
        refresh.clicked.connect(self.refresh)
        header.add_action(refresh)
        root.addWidget(header)

        self.demo_banner = DemoBanner(
            "Демо-режим: отправка имитируется. Реальная публикация возможна только через "
            "официальный Threads API после подключения аккаунта."
        )
        root.addWidget(self.demo_banner)

        stats = QHBoxLayout()
        stats.setSpacing(11)
        self.scheduled_card = StatCard("В очереди", "0", "запланировано", accent="accent")
        self.awaiting_card = StatCard("Ждут решения", "0", "нужно подтверждение", accent="gold")
        self.published_card = StatCard("Опубликовано", "0", "всего", accent="sage")
        self.failed_card = StatCard("Ошибки", "0", "требуют внимания", accent="danger")
        for card in (
            self.scheduled_card,
            self.awaiting_card,
            self.published_card,
            self.failed_card,
        ):
            stats.addWidget(card, 1)
        root.addLayout(stats)

        content = QHBoxLayout()
        content.setSpacing(14)
        calendar_card = Card()
        calendar_layout = QVBoxLayout(calendar_card)
        calendar_layout.setContentsMargins(14, 13, 14, 14)
        calendar_layout.setSpacing(8)
        calendar_title = QLabel("Календарь")
        calendar_title.setObjectName("h2")
        calendar_layout.addWidget(calendar_title)
        self.calendar = MarkedCalendar()
        self.calendar.setMinimumWidth(360)
        self.calendar.setMaximumWidth(460)
        self.calendar.setMinimumHeight(300)
        self.calendar.clicked.connect(self._on_date_clicked)
        self.calendar.currentPageChanged.connect(lambda *_: self._load_calendar_marks())
        calendar_layout.addWidget(self.calendar)
        legend = QHBoxLayout()
        for text, color in (
            ("запланировано", "#e07a5f"),
            ("ждёт подтверждения", "#e9c46a"),
            ("опубликовано", "#81b29a"),
        ):
            dot = QLabel("●")
            dot.setStyleSheet(f"color:{color};")
            legend.addWidget(dot)
            label = QLabel(text)
            label.setObjectName("small")
            legend.addWidget(label)
        legend.addStretch()
        calendar_layout.addLayout(legend)
        self.date_label = QLabel("Показаны все даты")
        self.date_label.setObjectName("small")
        calendar_layout.addWidget(self.date_label)
        reset = QPushButton("Сбросить фильтр даты")
        reset.setObjectName("ghost")
        reset.clicked.connect(self._reset_date_filter)
        calendar_layout.addWidget(reset)
        content.addWidget(calendar_card, 1)

        table_card = Card()
        table_layout = QVBoxLayout(table_card)
        table_layout.setContentsMargins(14, 13, 14, 14)
        table_layout.setSpacing(8)
        table_top = QHBoxLayout()
        title = QLabel("Очередь и история")
        title.setObjectName("h2")
        table_top.addWidget(title)
        table_top.addStretch()
        self.table_count = QLabel("")
        self.table_count.setObjectName("small")
        table_top.addWidget(self.table_count)
        table_layout.addLayout(table_top)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["КОГДА", "СТАТУС", "ТЕКСТ", "РЕЖИМ", "ТЕМА", ""]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(False)
        self.table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        self.table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(
            3, QHeaderView.ResizeMode.ResizeToContents
        )
        self.table.horizontalHeader().setSectionResizeMode(
            4, QHeaderView.ResizeMode.ResizeToContents
        )
        self.table.horizontalHeader().setSectionResizeMode(
            5, QHeaderView.ResizeMode.ResizeToContents
        )
        self.table.setColumnWidth(2, 380)
        table_layout.addWidget(self.table, 1)
        self.empty = EmptyState(
            "Очередь пуста",
            "Сгенерируйте пост и выберите «В очередь» — он появится здесь.",
        )
        self.empty.setVisible(False)
        table_layout.addWidget(self.empty)
        content.addWidget(table_card, 2)
        root.addLayout(content, 1)

    # ------------------------------------------------------------------ data
    def refresh(self) -> None:
        demo = self.context.settings.get_bool("demo_mode", True)
        self.demo_banner.setVisible(demo)
        counts = self.context.publishing.counts()
        self.scheduled_card.set_value(str(counts.get("scheduled", 0)))
        self.awaiting_card.set_value(str(counts.get("awaiting_approval", 0)))
        self.published_card.set_value(str(counts.get("published", 0)))
        self.failed_card.set_value(str(counts.get("failed", 0)))
        self._load_calendar_marks()
        self._load_table()

    def _load_calendar_marks(self) -> None:
        page = self.calendar.yearShown(), self.calendar.monthShown()
        labels = self.context.publishing.calendar_dates(*page)
        marks = {
            QDate(page[0], page[1], day): statuses for day, statuses in labels.items()
        }
        self.calendar.set_marks(marks)

    def _load_table(self) -> None:
        since = until = None
        if self.date_filter is not None:
            day = self.date_filter.toPython()
            local_start = datetime.combine(day, time.min).astimezone()
            local_end = datetime.combine(day, time.max).astimezone()
            since = local_start.astimezone(timezone.utc).replace(tzinfo=None)
            until = local_end.astimezone(timezone.utc).replace(tzinfo=None)
            self.date_label.setText(f"Фильтр: {self.date_filter.toString('dd.MM.yyyy')}")
        else:
            self.date_label.setText("Показаны все даты")
        publications = self.context.publishing.list_publications(
            since=since, until=until, limit=250
        )
        self.table.setRowCount(0)
        self.table_count.setText(f"{len(publications)} записей")
        self.empty.setVisible(not publications)
        self.table.setVisible(bool(publications))
        for row, publication in enumerate(publications):
            self.table.insertRow(row)
            self.table.setRowHeight(row, 54)
            when = QTableWidgetItem(local_str(publication.scheduled_at, "%d.%m %H:%M"))
            when.setToolTip(
                f"Создано: {local_str(publication.created_at)}\n"
                f"Опубликовано: {local_str(publication.published_at)}"
            )
            self.table.setItem(row, 0, when)
            tone = {
                "scheduled": "accent",
                "awaiting_approval": "gold",
                "published": "sage",
                "failed": "danger",
                "cancelled": "muted",
                "publishing": "blue",
                "uncertain": "danger",
            }.get(publication.status, "muted")
            badge = Badge(PUBLICATION_STATUS_LABELS.get(publication.status, publication.status), tone)
            badge.setContentsMargins(6, 0, 6, 0)
            if publication.status == "uncertain":
                badge.setToolTip(publication.last_error or UNCERTAIN_PUBLICATION_HINT)
            cell = QWidget()
            cell_layout = QHBoxLayout(cell)
            cell_layout.setContentsMargins(4, 0, 4, 0)
            cell_layout.addWidget(badge)
            cell_layout.addStretch()
            self.table.setCellWidget(row, 1, cell)
            text = QTableWidgetItem(" ".join(publication.text.split()))
            text.setToolTip(publication.text)
            self.table.setItem(row, 2, text)
            mode = "Демо" if publication.source == "demo" else (
                "Ручной" if publication.requires_manual_approval else "Авто"
            )
            self.table.setItem(row, 3, QTableWidgetItem(mode))
            self.table.setItem(row, 4, QTableWidgetItem(publication.topic or "—"))
            actions = self._actions_widget(publication)
            self.table.setCellWidget(row, 5, actions)
            if publication.status == "uncertain":
                text.setToolTip(
                    f"{publication.text}\n\nВнимание: "
                    f"{publication.last_error or UNCERTAIN_PUBLICATION_HINT}"
                )
            elif publication.last_error:
                text.setToolTip(f"{publication.text}\n\nОшибка: {publication.last_error}")

    def _actions_widget(self, publication) -> QWidget:
        widget = QWidget()
        layout = QHBoxLayout(widget)
        layout.setContentsMargins(2, 0, 2, 0)
        layout.setSpacing(4)
        if publication.status == "awaiting_approval":
            approve = QPushButton("Подтвердить")
            approve.setObjectName("primary")
            approve.clicked.connect(
                lambda _=False, pid=publication.id: self._approve(pid)
            )
            layout.addWidget(approve)
        elif publication.status == "scheduled":
            publish = QPushButton("Опубликовать")
            publish.setObjectName("primary")
            publish.clicked.connect(
                lambda _=False, pid=publication.id: self._approve(pid)
            )
            layout.addWidget(publish)
        if publication.status in {"scheduled", "awaiting_approval", "failed"}:
            edit = QPushButton("Изменить")
            edit.setObjectName("ghost")
            edit.clicked.connect(
                lambda _=False, pub=publication: self._edit(pub)
            )
            layout.addWidget(edit)
            move = QPushButton("Перенести")
            move.setObjectName("ghost")
            move.clicked.connect(
                lambda _=False, pub=publication: self._reschedule(pub)
            )
            layout.addWidget(move)
            cancel = QPushButton("Отменить")
            cancel.setObjectName("danger")
            cancel.clicked.connect(
                lambda _=False, pid=publication.id: self._cancel(pid)
            )
            layout.addWidget(cancel)
        if publication.status == "published" and publication.external_permalink:
            open_button = QPushButton("Открыть")
            open_button.setObjectName("ghost")
            open_button.clicked.connect(
                lambda _=False, url=publication.external_permalink: QDesktopServices.openUrl(
                    QUrl(url)
                )
            )
            layout.addWidget(open_button)
        if publication.status == "uncertain":
            warning = QLabel("Проверьте в Threads")
            warning.setObjectName("warning")
            warning.setToolTip(
                publication.last_error or UNCERTAIN_PUBLICATION_HINT
            )
            layout.addWidget(warning)
        return widget

    # ---------------------------------------------------------------- actions
    def _on_date_clicked(self, date: QDate) -> None:
        self.date_filter = date
        self._load_table()

    def _reset_date_filter(self) -> None:
        self.date_filter = None
        self._load_table()

    def _approve(self, publication_id: int) -> None:
        publication = self.context.publishing.get(publication_id)
        if publication is None:
            return
        demo = self.context.settings.get_bool("demo_mode", True)
        if not confirm_publish(self, publication.text, demo=demo):
            return
        self.notify("Публикую…")

        def done(result) -> None:
            self.notify(
                "Демо-публикация создана." if result.source == "demo" else "Пост опубликован.",
                "success",
            )
            self.refresh()
            self.signals.data_changed.emit()

        def failed(message: str) -> None:
            self.show_error(message, "Публикация")
            self.refresh()

        self.run_task(
            lambda: self.context.publishing.approve(publication_id),
            done,
            on_error=failed,
        )

    def _cancel(self, publication_id: int) -> None:
        if (
            QMessageBox.question(
                self,
                "Отменить публикацию",
                "Убрать пост из очереди?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        try:
            self.context.publishing.cancel(publication_id)
            self.notify("Публикация отменена.", "success")
            self.refresh()
            self.signals.data_changed.emit()
        except Exception as exc:  # noqa: BLE001
            self.show_error(str(exc))

    def _edit(self, publication) -> None:
        dialog = EditTextDialog(publication.text, "Редактировать публикацию", self)
        if dialog.exec() != EditTextDialog.DialogCode.Accepted:
            return
        try:
            self.context.publishing.update_text(publication.id, dialog.text())
            self.notify("Текст обновлён.", "success")
            self.refresh()
            self.signals.data_changed.emit()
        except Exception as exc:  # noqa: BLE001
            self.show_error(str(exc))

    def _reschedule(self, publication) -> None:
        dialog = ScheduleDialog(
            publication.text,
            default=publication.scheduled_at,
            manual=publication.requires_manual_approval,
            parent=self,
        )
        if dialog.exec() != ScheduleDialog.DialogCode.Accepted:
            return
        try:
            self.context.publishing.reschedule(publication.id, dialog.scheduled_at_utc())
            self.notify("Публикация перенесена.", "success")
            self.refresh()
            self.signals.data_changed.emit()
        except Exception as exc:  # noqa: BLE001
            self.show_error(str(exc))
