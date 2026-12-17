"""Regression tests for secret-safe errors in the main window."""

from __future__ import annotations

import unittest
from types import MethodType, SimpleNamespace
from unittest.mock import Mock

try:
    from threads_trend_hunter.ui.main_window import MainWindow
except ImportError:  # pragma: no cover
    MainWindow = None

TOKEN = "FAKE_MAIN_WINDOW_TOKEN_1234567890"


class _StatusBar:
    def __init__(self) -> None:
        self.message = ""

    def showMessage(self, message: str, timeout: int = 0) -> None:
        self.message = message


class _Stack:
    def __init__(self) -> None:
        self.current = None
        self.index = 0

    def currentWidget(self):
        return self.current

    def setCurrentIndex(self, index: int) -> None:
        self.index = index


class _Secrets:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def get(self, name: str):
        return self.values.get(name)


@unittest.skipIf(MainWindow is None, "PySide6 is not installed")
class MainWindowSanitizationTests(unittest.TestCase):
    def _window(self):
        context = SimpleNamespace(
            secrets=_Secrets({"threads_access_token": TOKEN}),
            accounts=SimpleNamespace(active_account=Mock(return_value=None)),
            settings=SimpleNamespace(
                get_bool=lambda _name, default=True: default,
                get=lambda _name, default="": default,
            ),
            ai=SimpleNamespace(configured=False),
            config=SimpleNamespace(db_path="test.db"),
            shutdown=Mock(),
        )
        status = _StatusBar()
        window = SimpleNamespace(
            context=context,
            pages={},
            nav_buttons={},
            stack=_Stack(),
            statusBar=lambda: status,
            _status=status,
            _closing=False,
        )
        for name in (
            "_secret_values",
            "_redact",
            "_safe_error",
            "navigate",
            "_data_changed",
            "_periodic_refresh",
            "_refresh_sidebar",
            "_show_toast",
            "closeEvent",
        ):
            setattr(window, name, MethodType(getattr(MainWindow, name), window))
        return window

    def test_navigate_error_is_redacted_in_log_and_toast(self):
        window = self._window()
        page = SimpleNamespace(
            refresh=Mock(side_effect=RuntimeError(f"token {TOKEN}"))
        )
        window.pages = {"dashboard": page}
        window.nav_buttons = {"dashboard": Mock()}
        window._refresh_sidebar = Mock()

        with self.assertLogs("threads_trend_hunter.ui", level="ERROR") as logs:
            window.navigate("dashboard")

        output = "\n".join(logs.output)
        self.assertNotIn(TOKEN, output)
        self.assertIn("RuntimeError", output)
        self.assertIn("dashboard", output)

        toast = window._status.message
        self.assertNotIn(TOKEN, toast)
        self.assertIn("Не удалось обновить страницу", toast)
        self.assertIn("RuntimeError", toast)

    def test_danger_toast_redacts_secrets_before_log_and_status(self):
        window = self._window()

        with self.assertLogs("threads_trend_hunter.ui", level="WARNING") as logs:
            window._show_toast(f"token {TOKEN}", "danger")

        output = "\n".join(logs.output)
        self.assertNotIn(TOKEN, output)
        self.assertIn("token", output)

        message = window._status.message
        self.assertNotIn(TOKEN, message)
        self.assertIn("token", message)

    def test_periodic_refresh_error_is_redacted(self):
        window = self._window()
        page = SimpleNamespace(
            refresh=Mock(side_effect=RuntimeError(f"token {TOKEN}"))
        )
        window.pages = {
            "dashboard": page,
            "publishing": SimpleNamespace(refresh=Mock()),
            "analytics": SimpleNamespace(refresh=Mock()),
        }
        window.stack.current = page
        window._refresh_sidebar = Mock()

        with self.assertLogs("threads_trend_hunter.ui", level="ERROR") as logs:
            window._periodic_refresh()

        output = "\n".join(logs.output)
        self.assertNotIn(TOKEN, output)
        self.assertIn("RuntimeError", output)
        self.assertIn("Периодическое обновление", output)

    def test_sidebar_error_is_redacted(self):
        window = self._window()
        window.context.accounts.active_account = Mock(
            side_effect=RuntimeError(f"token {TOKEN}")
        )

        with self.assertLogs("threads_trend_hunter.ui", level="ERROR") as logs:
            window._refresh_sidebar()

        output = "\n".join(logs.output)
        self.assertNotIn(TOKEN, output)
        self.assertIn("RuntimeError", output)
        self.assertIn("боковую панель", output)

    def test_data_changed_error_is_redacted(self):
        window = self._window()
        page = SimpleNamespace(
            refresh=Mock(side_effect=RuntimeError(f"token {TOKEN}"))
        )
        window.pages = {"dashboard": page}
        window.stack.current = page
        window._refresh_sidebar = Mock()

        with self.assertLogs("threads_trend_hunter.ui", level="ERROR") as logs:
            window._data_changed()

        output = "\n".join(logs.output)
        self.assertNotIn(TOKEN, output)
        self.assertIn("RuntimeError", output)
        self.assertIn("dashboard", output)

    def test_close_error_is_redacted(self):
        window = self._window()
        window.context.shutdown = Mock(side_effect=RuntimeError(f"token {TOKEN}"))
        event = Mock()

        with self.assertLogs("threads_trend_hunter.ui", level="ERROR") as logs:
            window.closeEvent(event)

        output = "\n".join(logs.output)
        self.assertNotIn(TOKEN, output)
        self.assertIn("RuntimeError", output)
        self.assertIn("завершении приложения", output)
        event.accept.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
