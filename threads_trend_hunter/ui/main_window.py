"""Main application window and sidebar navigation."""

from __future__ import annotations

import logging

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..integrations.threads_api import redact_secrets
from ..utils import local_str, parse_datetime
from .pages.analytics import AnalyticsPage
from .pages.dashboard import DashboardPage
from .pages.generator import GeneratorPage
from .pages.library import LibraryPage
from .pages.publishing import PublishingPage
from .pages.settings import SettingsPage
from .pages.trends import TrendHunterPage
from .widgets import AppSignals

log = logging.getLogger("threads_trend_hunter.ui")

_SECRET_NAMES = (
    "openai_api_key",
    "threads_access_token",
    "threads_refresh_token",
    "threads_app_secret",
)

NAV_ITEMS = [
    ("dashboard", "◫", "Dashboard"),
    ("trends", "✦", "Trend Hunter"),
    ("generator", "✎", "AI Generator"),
    ("library", "▥", "Идеи"),
    ("publishing", "▤", "Publishing"),
    ("analytics", "◔", "Analytics"),
    ("settings", "⚙", "Settings"),
]


class MainWindow(QMainWindow):
    def __init__(self, context) -> None:
        super().__init__()
        self.context = context
        self.signals = AppSignals()
        self.setWindowTitle("Threads Trend Hunter")
        self.resize(1440, 920)
        self.setMinimumSize(1120, 720)
        self._closing = False

        root = QWidget()
        root.setObjectName("appRoot")
        self.setCentralWidget(root)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._build_sidebar())

        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)

        self.pages = {
            "dashboard": DashboardPage(context, self.signals),
            "trends": TrendHunterPage(context, self.signals),
            "generator": GeneratorPage(context, self.signals),
            "library": LibraryPage(context, self.signals),
            "publishing": PublishingPage(context, self.signals),
            "analytics": AnalyticsPage(context, self.signals),
            "settings": SettingsPage(context, self.signals),
        }
        for page in self.pages.values():
            self.stack.addWidget(page)

        self.signals.navigate.connect(self.navigate)
        self.signals.open_generator.connect(self._open_generator)
        self.signals.open_trend.connect(lambda _tid: self.navigate("trends"))
        self.signals.toast_message.connect(self._show_toast)
        self.signals.data_changed.connect(self._data_changed)

        self._timer = QTimer(self)
        self._timer.setInterval(60_000)
        self._timer.timeout.connect(self._periodic_refresh)
        self._timer.start()

        self.navigate("dashboard")
        self._refresh_sidebar()

    def _secret_values(self) -> tuple[str, ...]:
        values: list[str] = []
        for name in _SECRET_NAMES:
            try:
                value = self.context.secrets.get(name)
            except Exception:  # noqa: BLE001 - optional secret source
                continue
            if value:
                values.append(str(value))
        return tuple(values)

    def _redact(self, text: str) -> str:
        return redact_secrets(text, *self._secret_values())

    def _safe_error(self, exc: BaseException) -> str:
        message = str(exc) or type(exc).__name__
        return f"{type(exc).__name__}: {self._redact(message)}"

    # ----------------------------------------------------------------- sidebar
    def _build_sidebar(self) -> QWidget:
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(224)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(16, 22, 16, 18)
        layout.setSpacing(5)

        logo = QLabel("THREADS")
        logo.setObjectName("logoMark")
        layout.addWidget(logo)
        sub = QLabel("TREND HUNTER")
        sub.setObjectName("logoSub")
        layout.addWidget(sub)
        layout.addSpacing(24)

        self.nav_buttons: dict[str, QPushButton] = {}
        for key, icon, label in NAV_ITEMS:
            button = QPushButton(f"{icon}   {label}")
            button.setObjectName("nav")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _=False, page_key=key: self.navigate(page_key))
            layout.addWidget(button)
            self.nav_buttons[key] = button
        layout.addStretch()

        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet("color:#2a2521;")
        layout.addWidget(divider)
        layout.addSpacing(8)

        self.sidebar_connection = QLabel("Проверяю…")
        self.sidebar_connection.setObjectName("small")
        self.sidebar_connection.setWordWrap(True)
        layout.addWidget(self.sidebar_connection)
        self.sidebar_ai = QLabel("")
        self.sidebar_ai.setObjectName("small")
        layout.addWidget(self.sidebar_ai)
        self.sidebar_sync = QLabel("")
        self.sidebar_sync.setObjectName("small")
        self.sidebar_sync.setWordWrap(True)
        layout.addWidget(self.sidebar_sync)
        layout.addSpacing(8)
        version = QLabel("v1.0 · локальное приложение")
        version.setObjectName("small")
        layout.addWidget(version)
        return sidebar

    # -------------------------------------------------------------- navigation
    def navigate(self, key: str) -> None:
        if key not in self.pages:
            return
        page_index = list(self.pages).index(key)
        page = self.pages[key]
        already_open = self.stack.currentWidget() is page
        self.stack.setCurrentIndex(page_index)
        for page_key, button in self.nav_buttons.items():
            button.setChecked(page_key == key)
        # Never throw away unsaved edits in the generator by re-rendering it
        # when the user clicks its already active navigation item.
        if already_open and key == "generator":
            self._refresh_sidebar()
            return
        try:
            page.refresh()
        except Exception as exc:  # noqa: BLE001
            safe = self._safe_error(exc)
            log.error("Ошибка обновления страницы %s: %s", key, safe)
            self._show_toast(f"Не удалось обновить страницу: {safe}", "danger")
        self._refresh_sidebar()

    def _open_generator(self, trend_id: int) -> None:
        self.navigate("generator")
        self.pages["generator"].set_trend(trend_id)
        self.stack.setCurrentWidget(self.pages["generator"])
        for key, button in self.nav_buttons.items():
            button.setChecked(key == "generator")

    # --------------------------------------------------------------- refresh
    def _data_changed(self) -> None:
        self._refresh_sidebar()
        current = self.stack.currentWidget()
        if current is self.pages.get("dashboard") or current is self.pages.get("library"):
            page_key = "library" if current is self.pages.get("library") else "dashboard"
            try:
                current.refresh()
            except Exception as exc:  # noqa: BLE001
                log.error(
                    "Ошибка обновления страницы %s: %s",
                    page_key,
                    self._safe_error(exc),
                )

    def _periodic_refresh(self) -> None:
        self._refresh_sidebar()
        current = self.stack.currentWidget()
        if current in (self.pages["dashboard"], self.pages["publishing"], self.pages["analytics"]):
            try:
                current.refresh()
            except Exception as exc:  # noqa: BLE001
                log.error(
                    "Периодическое обновление не удалось: %s",
                    self._safe_error(exc),
                )

    def _refresh_sidebar(self) -> None:
        try:
            account = self.context.accounts.active_account()
            demo = self.context.settings.get_bool("demo_mode", True)
            if account:
                self.sidebar_connection.setText(
                    f"{'ДЕМО · ' if demo else ''}@{account.username or 'аккаунт'}"
                )
            else:
                self.sidebar_connection.setText("Аккаунт не подключён")
            self.sidebar_ai.setText(
                "AI: подключён" if self.context.ai.configured else "AI: локальный режим"
            )
            last_sync = self.context.settings.get("last_trend_sync", "")
            dt = parse_datetime(last_sync)
            self.sidebar_sync.setText(
                f"Сбор: {local_str(dt, '%d.%m %H:%M') if dt else 'ещё не было'}"
            )
            self.statusBar().showMessage(
                f"{self.sidebar_connection.text()}   ·   {self.sidebar_ai.text()}   ·   "
                f"БД: {self.context.config.db_path}"
            )
        except Exception as exc:  # noqa: BLE001
            log.error(
                "Не удалось обновить боковую панель: %s",
                self._safe_error(exc),
            )

    def _show_toast(self, message: str, tone: str = "info") -> None:
        prefix = {"success": "✓", "warning": "!", "danger": "×"}.get(tone, "·")
        if tone == "danger":
            message = self._redact(message)
            log.warning("UI: %s", message)
        self.statusBar().showMessage(f"{prefix} {message}", 8000)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self._closing:
            event.accept()
            return
        self._closing = True
        try:
            self.context.shutdown()
        except Exception as exc:  # noqa: BLE001
            log.error(
                "Ошибка при завершении приложения: %s",
                self._safe_error(exc),
            )
        event.accept()
