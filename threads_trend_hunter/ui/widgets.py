"""Reusable widgets and the small Qt worker layer."""

from __future__ import annotations

import logging
from typing import Callable, Iterable

from PySide6.QtCore import QDate, QObject, QRectF, Qt, QThreadPool, QRunnable, Signal, Slot
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QCalendarWidget,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..utils import format_count
from ..integrations.threads_api import (
    ThreadsAPIError,
    describe_api_error,
    redact_secrets,
)

log = logging.getLogger("threads_trend_hunter.ui.worker")

# Values that must never reach the UI or the log from a background task.
# They are captured on the GUI thread when a Worker is created.
_SECRET_NAMES = (
    "threads_access_token",
    "threads_refresh_token",
    "threads_app_secret",
    "openai_api_key",
)

ACCENT = QColor("#e07a5f")
SAGE = QColor("#81b29a")
GOLD = QColor("#e9c46a")
MUTED = QColor("#8f867b")


class AppSignals(QObject):
    navigate = Signal(str)
    toast_message = Signal(str, str)
    data_changed = Signal()
    open_generator = Signal(int)
    open_trend = Signal(int)


class WorkerSignals(QObject):
    result = Signal(object)
    error = Signal(str)
    done = Signal()


class Worker(QRunnable):
    def __init__(
        self,
        fn: Callable,
        *args,
        secret_values: Iterable[str] = (),
        **kwargs,
    ) -> None:
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.secret_values = tuple(value for value in secret_values if value)
        self.signals = WorkerSignals()
        self.setAutoDelete(False)

    @Slot()
    def run(self) -> None:
        try:
            result = self.fn(*self.args, **self.kwargs)
        except Exception as exc:  # noqa: BLE001
            # API-3: the UI never sees a traceback or an unredacted message.
            # Full diagnostics stay in the log, but even there tokens are
            # masked before they can reach app.log.
            safe = redact_secrets(
                describe_api_error(exc)
                if isinstance(exc, ThreadsAPIError)
                else (str(exc) or type(exc).__name__),
                *self.secret_values,
            )
            log.error(
                "Фоновая задача завершилась с ошибкой (%s): %s",
                type(exc).__name__,
                safe,
            )
            self.signals.error.emit(safe)
        else:
            self.signals.result.emit(result)
        finally:
            self.signals.done.emit()


class BasePage(QWidget):
    def __init__(self, context, signals: AppSignals, parent=None) -> None:
        super().__init__(parent)
        self.context = context
        self.signals = signals
        self._workers: list[Worker] = []

    def _secret_values(self) -> tuple[str, ...]:
        """Read current secrets on the GUI thread for Worker log redaction."""
        store = getattr(self.context, "secrets", None)
        if store is None:
            return ()
        values: list[str] = []
        for name in _SECRET_NAMES:
            try:
                value = store.get(name)
            except Exception:  # noqa: BLE001 - redaction must not break the UI
                continue
            if value:
                values.append(value)
        return tuple(values)

    def notify(self, message: str, tone: str = "info") -> None:
        self.signals.toast_message.emit(message, tone)

    def refresh(self) -> None:  # pragma: no cover - overridden by pages
        pass

    def run_task(
        self,
        fn: Callable,
        on_result: Callable | None = None,
        *,
        on_error: Callable[[str], None] | None = None,
        on_done: Callable | None = None,
    ) -> None:
        worker = Worker(fn, secret_values=self._secret_values())
        self._workers.append(worker)

        def cleanup() -> None:
            if worker in self._workers:
                self._workers.remove(worker)
            if on_done:
                on_done()

        def handle_error(message: str) -> None:
            if on_error:
                on_error(message)
            else:
                self.show_error(message)

        worker.signals.result.connect(on_result or (lambda _result: None))
        worker.signals.error.connect(handle_error)
        worker.signals.done.connect(cleanup)
        QThreadPool.globalInstance().start(worker)

    def show_error(self, message: str, title: str = "Ошибка") -> None:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(title)
        box.setText(message)
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.exec()

    def set_busy(self, button: QPushButton | None, busy: bool, text: str = "Подождите…") -> None:
        if button is None:
            return
        if busy:
            self._busy_text = button.text() if not hasattr(self, "_busy_text") else self._busy_text
            button.setEnabled(False)
            button.setText(text)
        else:
            button.setEnabled(True)
            button.setText(getattr(self, "_busy_text", button.text()))


class Card(QFrame):
    def __init__(self, parent=None, *, soft: bool = False, accent: bool = False) -> None:
        super().__init__(parent)
        self.setObjectName("accentCard" if accent else ("softCard" if soft else "card"))
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)


class Badge(QLabel):
    STYLES = {
        "accent": ("#f0a48d", "#3b241d", "#7d4435"),
        "sage": ("#a7d4bd", "#1e2c26", "#3e5b4e"),
        "gold": ("#f0d48a", "#302716", "#5d4a29"),
        "muted": ("#b7aea3", "#211e1b", "#3a332c"),
        "danger": ("#f2a09d", "#331817", "#6b3431"),
        "blue": ("#9dc4e8", "#192631", "#355269"),
    }

    def __init__(self, text: str = "", tone: str = "muted", parent=None) -> None:
        super().__init__(text, parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.set_tone(tone)

    def set_tone(self, tone: str) -> None:
        color, bg, border = self.STYLES.get(tone, self.STYLES["muted"])
        self.setStyleSheet(
            f"color:{color};background:{bg};border:1px solid {border};"
            "border-radius:9px;padding:3px 8px;font-size:10px;font-weight:700;"
        )


class StatCard(Card):
    def __init__(
        self,
        title: str,
        value: str = "—",
        hint: str = "",
        *,
        accent: str = "accent",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setMinimumHeight(116)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 15, 18, 15)
        layout.setSpacing(4)
        header = QHBoxLayout()
        self.title_label = QLabel(title.upper())
        self.title_label.setObjectName("small")
        self.title_label.setStyleSheet("letter-spacing:1px;font-weight:700;")
        dot = QLabel("●")
        dot.setStyleSheet(f"color:{_tone_color(accent)};font-size:9px;")
        header.addWidget(self.title_label)
        header.addStretch()
        header.addWidget(dot)
        layout.addLayout(header)
        self.value_label = QLabel(value)
        self.value_label.setStyleSheet("font-size:30px;font-weight:800;color:#fbf8f2;")
        layout.addWidget(self.value_label)
        self.hint_label = QLabel(hint)
        self.hint_label.setObjectName("small")
        self.hint_label.setWordWrap(True)
        layout.addWidget(self.hint_label)

    def set_value(self, value: str, hint: str | None = None) -> None:
        self.value_label.setText(value)
        if hint is not None:
            self.hint_label.setText(hint)


class PageHeader(QWidget):
    def __init__(self, title: str, subtitle: str = "", parent=None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        text_column = QVBoxLayout()
        text_column.setSpacing(3)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("h1")
        text_column.addWidget(self.title_label)
        self.subtitle_label = QLabel(subtitle)
        self.subtitle_label.setObjectName("muted")
        self.subtitle_label.setWordWrap(True)
        text_column.addWidget(self.subtitle_label)
        layout.addLayout(text_column, 1)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(8)
        layout.addLayout(self.actions)

    def add_action(self, widget: QWidget) -> QWidget:
        self.actions.addWidget(widget)
        return widget


class SectionHeader(QWidget):
    def __init__(self, title: str, subtitle: str = "", parent=None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        text = QVBoxLayout()
        text.setSpacing(2)
        label = QLabel(title)
        label.setObjectName("h2")
        text.addWidget(label)
        if subtitle:
            sub = QLabel(subtitle)
            sub.setObjectName("small")
            text.addWidget(sub)
        layout.addLayout(text)
        layout.addStretch()
        self.actions = QHBoxLayout()
        self.actions.setSpacing(6)
        layout.addLayout(self.actions)


class EmptyState(QWidget):
    def __init__(self, title: str, description: str = "", parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 34, 24, 34)
        layout.setSpacing(6)
        icon = QLabel("◇")
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setStyleSheet("font-size:30px;color:#5c5147;")
        layout.addWidget(icon)
        label = QLabel(title)
        label.setObjectName("h3")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(label)
        if description:
            desc = QLabel(description)
            desc.setObjectName("muted")
            desc.setWordWrap(True)
            desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(desc)


class DemoBanner(QFrame):
    def __init__(self, text: str, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("demoBanner")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(10)
        badge = Badge("DEMO", "gold")
        layout.addWidget(badge)
        label = QLabel(text)
        label.setObjectName("muted")
        label.setWordWrap(True)
        layout.addWidget(label, 1)


class ScoreRing(QWidget):
    def __init__(self, score: float = 0, parent=None) -> None:
        super().__init__(parent)
        self.score = score
        self.setFixedSize(66, 66)

    def set_score(self, score: float) -> None:
        self.score = max(0.0, min(100.0, float(score)))
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(5, 5, self.width() - 10, self.height() - 10)
        painter.setPen(QPen(QColor("#2d2823"), 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(rect, 0, 360 * 16)
        color = ACCENT if self.score < 70 else SAGE
        painter.setPen(QPen(color, 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(rect, 90 * 16, -int(360 * 16 * self.score / 100))
        painter.setPen(QColor("#fbf8f2"))
        font = QFont()
        font.setPointSize(13)
        font.setWeight(QFont.Weight.Bold)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, f"{self.score:.0f}")


class BarList(QWidget):
    """Lightweight horizontal bar chart drawn with QPainter."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.rows: list[dict] = []
        self.setMinimumHeight(60)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_rows(self, rows: list[dict], *, value_key: str = "avg_engagement", label_key: str = "label") -> None:
        self.rows = rows[:8]
        self._value_key = value_key
        self._label_key = label_key
        self.setMinimumHeight(max(60, 38 * len(self.rows) + 24))
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.rows:
            painter.setPen(MUTED)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Пока нет данных")
            return
        maximum = max(float(row.get(self._value_key, 0) or 0) for row in self.rows) or 1
        fonts = QFont()
        fonts.setPointSize(9)
        painter.setFont(fonts)
        metrics = QFontMetrics(fonts)
        left = 6
        right = self.width() - 6
        label_width = min(180, max(110, int(self.width() * 0.32)))
        for index, row in enumerate(self.rows):
            y = 10 + index * 38
            label = str(row.get(self._label_key, "—"))
            value = float(row.get(self._value_key, 0) or 0)
            painter.setPen(QColor("#d8d0c6"))
            elided = metrics.elidedText(label, Qt.TextElideMode.ElideRight, label_width - 10)
            painter.drawText(left, y + 16, elided)
            bar_left = left + label_width
            bar_width = max(40, right - bar_left - 74)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#241f1b"))
            painter.drawRoundedRect(QRectF(bar_left, y + 4, bar_width, 12), 6, 6)
            fill = max(3.0, bar_width * value / maximum)
            color = ACCENT if index else SAGE
            painter.setBrush(color)
            painter.drawRoundedRect(QRectF(bar_left, y + 4, fill, 12), 6, 6)
            painter.setPen(QColor("#a59c90"))
            painter.drawText(
                int(bar_left + bar_width + 8), y + 15, _compact(value)
            )


class MarkedCalendar(QCalendarWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._marks: dict[QDate, set[str]] = {}
        self.setGridVisible(False)
        self.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
        self.setHorizontalHeaderFormat(QCalendarWidget.HorizontalHeaderFormat.ShortDayNames)
        self.setFirstDayOfWeek(Qt.DayOfWeek.Monday)

    def set_marks(self, marks: dict) -> None:
        self._marks = {}
        for date, statuses in marks.items():
            if isinstance(date, QDate):
                self._marks[date] = set(statuses)
        self.updateCells()

    def paintCell(self, painter: QPainter, rect, date: QDate) -> None:  # noqa: N802
        super().paintCell(painter, rect, date)
        statuses = self._marks.get(date)
        if not statuses:
            return
        painter.save()
        colors = []
        if "awaiting_approval" in statuses:
            colors.append(GOLD)
        if "scheduled" in statuses:
            colors.append(ACCENT)
        if "published" in statuses:
            colors.append(SAGE)
        if not colors:
            colors.append(MUTED)
        total = len(colors)
        start_x = rect.center().x() - (total - 1) * 4
        painter.setPen(Qt.PenStyle.NoPen)
        for index, color in enumerate(colors[:4]):
            painter.setBrush(color)
            painter.drawEllipse(QRectF(start_x + index * 8 - 2.5, rect.bottom() - 7, 5, 5))
        painter.restore()


class ToggleRow(QWidget):
    def __init__(self, title: str, description: str = "", parent=None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 3, 0, 3)
        text = QVBoxLayout()
        text.setSpacing(2)
        self.title = QLabel(title)
        self.title.setObjectName("h3")
        text.addWidget(self.title)
        if description:
            desc = QLabel(description)
            desc.setObjectName("small")
            desc.setWordWrap(True)
            text.addWidget(desc)
        layout.addLayout(text, 1)
        self.control_holder = QHBoxLayout()
        layout.addLayout(self.control_holder)

    def add_control(self, widget: QWidget) -> QWidget:
        self.control_holder.addWidget(widget)
        return widget


def clear_layout(layout: QLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        child = item.widget()
        if child is not None:
            child.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


def _tone_color(tone: str) -> str:
    return {
        "accent": "#e07a5f",
        "sage": "#81b29a",
        "gold": "#e9c46a",
        "danger": "#ef8a87",
        "blue": "#7fb3d5",
    }.get(tone, "#a59c90")


def _compact(value: float) -> str:
    if value >= 1000:
        return format_count(int(value))
    if value >= 10:
        return f"{value:.0f}"
    return f"{value:.1f}"
