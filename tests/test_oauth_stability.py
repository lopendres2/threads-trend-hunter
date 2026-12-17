from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse
from unittest.mock import Mock, patch

from threads_trend_hunter.context import create_context
from threads_trend_hunter.integrations.oauth import (
    DEFAULT_REDIRECT_URI,
    LocalOAuthServer,
    OAuthCallback,
    OAuthCancelled,
    OAuthError,
    OAuthStateGuard,
    OAuthTimeout,
    normalize_redirect_uri,
    parse_callback_url,
)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QApplication
    from shiboken6 import delete as delete_qt_object
except ImportError:  # pragma: no cover
    QApplication = None
    QDesktopServices = None
    delete_qt_object = None

CALLBACK = "http://127.0.0.1:8765/callback"


def _query(url: str) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(urlparse(url).query).items()}


class LocalServerWaitTests(unittest.TestCase):
    def test_wait_timeout_is_explicit(self):
        server = LocalOAuthServer()
        started = time.monotonic()
        with self.assertRaises(OAuthTimeout) as ctx:
            server.wait(timeout=0.05)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertIn("истекло", str(ctx.exception))
        server.stop()

    def test_cancel_unblocks_wait_promptly(self):
        server = LocalOAuthServer()
        outcome: list[str] = []

        def run() -> None:
            try:
                server.wait(timeout=10)
            except OAuthCancelled:
                outcome.append("cancelled")
            except BaseException as exc:  # noqa: BLE001
                outcome.append(type(exc).__name__)

        thread = threading.Thread(target=run)
        thread.start()
        time.sleep(0.1)
        server.cancel()
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcome, ["cancelled"])

    def test_wait_after_cancel_raises_cancelled(self):
        server = LocalOAuthServer()
        server.cancel()
        with self.assertRaises(OAuthCancelled):
            server.wait(timeout=1)

    def test_only_first_callback_is_delivered(self):
        server = LocalOAuthServer()
        first = OAuthCallback(code="one", state="s")
        self.assertTrue(server._deliver(first))
        # A second redirect must never block the HTTP handler or be processed.
        self.assertFalse(server._deliver(OAuthCallback(code="two", state="s")))
        self.assertEqual(server.wait(timeout=0.5).code, "one")
        with self.assertRaises(OAuthTimeout):
            server.wait(timeout=0.05)
        server.stop()

    def test_cancel_ignores_late_callbacks(self):
        server = LocalOAuthServer()
        server.cancel()
        self.assertFalse(server._deliver(OAuthCallback(code="late")))
        with self.assertRaises(OAuthCancelled):
            server.wait(timeout=0.1)

    def test_stop_is_idempotent(self):
        server = LocalOAuthServer()
        server.stop()
        server.stop()
        server.cancel()
        server.cancel()

    def test_explicit_state_is_used_in_authorize_url(self):
        server = LocalOAuthServer(state="fixed-state")
        url = server.authorize_url("app-id")
        self.assertEqual(_query(url)["state"], "fixed-state")

    def test_server_and_dialog_share_one_canonical_redirect_uri(self):
        self.assertEqual(LocalOAuthServer().redirect_uri, CALLBACK)
        self.assertEqual(DEFAULT_REDIRECT_URI, CALLBACK)
        self.assertEqual(normalize_redirect_uri(f"  {CALLBACK}  "), CALLBACK)
        with self.assertRaises(ValueError):
            normalize_redirect_uri(f"{CALLBACK}/")
        with self.assertRaises(ValueError):
            normalize_redirect_uri("http://127.0.0.1:8765/callback#fragment")


class OAuthStateGuardTests(unittest.TestCase):
    def test_state_is_single_use(self):
        guard = OAuthStateGuard()
        state = guard.issue()
        self.assertEqual(
            guard.consume(OAuthCallback(code="code-1", state=state)), "code-1"
        )
        with self.assertRaises(RuntimeError):
            guard.consume(OAuthCallback(code="code-1", state=state))

    def test_wrong_state_does_not_consume_the_pending_state(self):
        guard = OAuthStateGuard()
        state = guard.issue()
        with self.assertRaises(RuntimeError):
            guard.consume(OAuthCallback(code="code-1", state="wrong"))
        with self.assertRaises(RuntimeError):
            guard.consume(OAuthCallback(code="code-1"))
        self.assertEqual(guard.peek(), state)
        self.assertEqual(
            guard.consume(OAuthCallback(code="code-1", state=state)), "code-1"
        )

    def test_code_cannot_be_claimed_twice(self):
        guard = OAuthStateGuard()
        state_one = guard.issue()
        guard.consume(OAuthCallback(code="same-code", state=state_one))
        state_two = guard.issue()
        with self.assertRaises(OAuthError):
            guard.consume(OAuthCallback(code="same-code", state=state_two))

    def test_reset_invalidates_previous_state_and_codes(self):
        guard = OAuthStateGuard()
        old = guard.issue()
        guard.consume(OAuthCallback(code="code-1", state=old))
        guard.reset()
        self.assertEqual(guard.peek(), "")
        with self.assertRaises(RuntimeError):
            guard.consume(OAuthCallback(code="code-1", state=old))
        fresh = guard.issue()
        self.assertNotEqual(fresh, old)
        self.assertEqual(
            guard.consume(OAuthCallback(code="code-1", state=fresh)), "code-1"
        )

    def test_error_callback_is_redacted_and_state_is_consumed(self):
        guard = OAuthStateGuard()
        state = guard.issue()
        secret = "SUPER_SECRET_CODE_123"
        with self.assertRaises(OAuthError) as ctx:
            guard.consume(
                OAuthCallback(
                    state=state,
                    error="access_denied",
                    error_description=f"User denied; code={secret}",
                )
            )
        self.assertNotIn(secret, str(ctx.exception))
        with self.assertRaises(RuntimeError):
            guard.consume(OAuthCallback(code="code", state=state))


@unittest.skipIf(QApplication is None, "PySide6 is not installed")
class OAuthDialogFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()
        self.context.secrets._keyring = None

    def tearDown(self) -> None:
        self.context.shutdown()
        self.tmp.cleanup()

    def _dialog(self):
        from threads_trend_hunter.ui.dialogs import OAuthDialog

        dialog = OAuthDialog(self.context)
        dialog.client_id.setText("app-id")
        dialog.client_secret.setText("app-secret")
        return dialog

    def test_form_fields_are_not_clipped_by_dialog_height(self):
        from threads_trend_hunter.ui.theme import APP_QSS

        previous = self.app.styleSheet()
        self.app.setStyleSheet(APP_QSS)
        dialog = self._dialog()
        try:
            dialog.show()
            self.app.processEvents()
            for field in (
                dialog.client_id,
                dialog.client_secret,
                dialog.redirect_uri,
                dialog.manual_uri,
            ):
                self.assertGreaterEqual(
                    field.height(), field.sizeHint().height(), field.objectName()
                )
            self.assertGreaterEqual(dialog.minimumHeight(), 600)
        finally:
            dialog.close()
            dialog.deleteLater()
            self.app.setStyleSheet(previous)

    def test_manual_authorize_url_without_local_server(self):
        dialog = self._dialog()
        url = dialog._prepare_manual_authorize()

        self.assertIsNotNone(url)
        self.assertIsNone(dialog._server)
        query = _query(url)
        self.assertEqual(query["client_id"], "app-id")
        self.assertEqual(query["redirect_uri"], CALLBACK)
        self.assertEqual(query["state"], dialog._states.peek())
        self.assertEqual(dialog.manual_authorize_url.text(), url)
        dialog.deleteLater()

    def test_manual_callback_is_accepted_once(self):
        dialog = self._dialog()
        url = dialog._prepare_manual_authorize()
        state = _query(url)["state"]
        callback = parse_callback_url(f"{CALLBACK}?code=manu-1&state={state}")

        self.assertEqual(dialog._consume_callback(callback), "manu-1")
        with self.assertRaises(OAuthError):
            dialog._consume_callback(callback)
        dialog.deleteLater()

    def test_manual_callback_without_state_is_rejected(self):
        dialog = self._dialog()
        dialog._prepare_manual_authorize()
        with self.assertRaises(OAuthError) as ctx:
            dialog._consume_callback(parse_callback_url(f"{CALLBACK}?code=abc"))
        self.assertIn("state", str(ctx.exception))
        dialog.deleteLater()

    def test_manual_callback_with_wrong_state_is_rejected(self):
        dialog = self._dialog()
        dialog._prepare_manual_authorize()
        with self.assertRaises(OAuthError):
            dialog._consume_callback(
                parse_callback_url(f"{CALLBACK}?code=abc&state=wrong")
            )
        dialog.deleteLater()

    def test_new_manual_flow_invalidates_old_state(self):
        dialog = self._dialog()
        first = _query(dialog._prepare_manual_authorize())["state"]
        second = _query(dialog._prepare_manual_authorize())["state"]
        self.assertNotEqual(first, second)
        with self.assertRaises(OAuthError):
            dialog._consume_callback(
                parse_callback_url(f"{CALLBACK}?code=abc&state={first}")
            )
        self.assertEqual(
            dialog._consume_callback(
                parse_callback_url(f"{CALLBACK}?code=abc&state={second}")
            ),
            "abc",
        )
        dialog.deleteLater()

    def test_repeated_code_claims_are_rejected(self):
        dialog = self._dialog()
        state = _query(dialog._prepare_manual_authorize())["state"]
        callback = parse_callback_url(f"{CALLBACK}?code=same&state={state}")
        dialog._consume_callback(callback)
        fresh_state = dialog._states.issue()
        with self.assertRaises(OAuthError) as ctx:
            dialog._consume_callback(
                parse_callback_url(f"{CALLBACK}?code=same&state={fresh_state}")
            )
        self.assertIn("уже использован", str(ctx.exception))
        dialog.deleteLater()

    def test_restarting_browser_flow_uses_a_new_state(self):
        dialog = self._dialog()
        with patch.object(LocalOAuthServer, "start"), patch.object(
            QDesktopServices, "openUrl", return_value=True
        ):
            dialog._start_browser()
            first_server = dialog._server
            first_state = dialog._states.peek()
            dialog._start_browser()
            second_server = dialog._server
            second_state = dialog._states.peek()

            self.assertNotEqual(first_state, second_state)
            self.assertIsNot(first_server, second_server)
            self.assertTrue(first_server.cancelled)
            dialog.close()
            time.sleep(0.4)
            self.app.processEvents()
        dialog.deleteLater()

    def test_closing_during_wait_cancels_worker_without_ui_errors(self):
        dialog = self._dialog()
        with patch.object(LocalOAuthServer, "start"), patch.object(
            QDesktopServices, "openUrl", return_value=True
        ), patch(
            "threads_trend_hunter.ui.dialogs.QMessageBox.warning"
        ) as warning:
            dialog._start_browser()
            self.assertIsNotNone(dialog._worker)
            dialog.close()
            # Repeated close must be harmless.
            dialog.close()
            time.sleep(0.4)
            self.app.processEvents()

        self.assertEqual(warning.call_count, 0)
        self.assertIsNone(dialog._server)
        self.assertIsNone(dialog._worker)
        dialog.deleteLater()

    def test_no_signals_reach_a_destroyed_dialog(self):
        dialog = self._dialog()
        gate = threading.Event()

        def slow_exchange(*_args):
            gate.wait(3)
            raise RuntimeError("late failure")

        with patch.object(dialog, "_exchange", side_effect=slow_exchange), patch(
            "threads_trend_hunter.ui.dialogs.QMessageBox.warning"
        ) as warning:
            state = dialog._states.issue()
            dialog.manual_uri.setText(f"{CALLBACK}?code=late&state={state}")
            dialog._exchange_manual_uri()
            self.assertIsNotNone(dialog._worker)

            # Force C++ destruction without close()/reject() so the test does
            # not depend on deferred-delete event processing.
            delete_qt_object(dialog)
            gate.set()
            time.sleep(0.4)
            self.app.processEvents()

            # The worker emitted error/done, but they were disconnected.
            self.assertEqual(warning.call_count, 0)

    def test_manual_exchange_runs_once_and_disables_buttons(self):
        dialog = self._dialog()
        state = dialog._states.issue()
        gate = threading.Event()

        def slow_exchange(*_args):
            gate.wait(3)
            return "TOKEN"

        with patch.object(dialog, "_exchange", side_effect=slow_exchange), patch.object(
            dialog, "_success"
        ) as success:
            dialog.manual_uri.setText(f"{CALLBACK}?code=only-one&state={state}")
            dialog._exchange_manual_uri()
            self.assertFalse(dialog.manual_exchange_button.isEnabled())
            # A second click while the first exchange is running is ignored.
            dialog.manual_uri.setText(f"{CALLBACK}?code=only-one&state={state}")
            with patch(
                "threads_trend_hunter.ui.dialogs.QMessageBox.information"
            ) as info:
                dialog._exchange_manual_uri()
            info.assert_called_once()
            gate.set()
            time.sleep(0.4)
            self.app.processEvents()
            self.assertEqual(success.call_count, 1)
        dialog.deleteLater()

    def test_oauth_worker_receives_exact_app_secret(self):
        dialog = self._dialog()
        captured = {}

        class _FakeWorker:
            def __init__(self, fn, *args, **kwargs):
                captured["worker"] = self
                self.fn = fn
                self.args = args
                self.secret_values = kwargs.get("secret_values", ())
                self.signals = SimpleNamespace(
                    result=Mock(), error=Mock(), done=Mock()
                )

        with patch("threads_trend_hunter.ui.dialogs.Worker", _FakeWorker), patch(
            "threads_trend_hunter.ui.dialogs.QThreadPool.globalInstance"
        ):
            dialog._start_worker(
                lambda: None, secret_values=("FAKE_OAUTH_SECRET_123",)
            )

        secret_values = captured["worker"].secret_values
        self.assertIn("FAKE_OAUTH_SECRET_123", secret_values)
        self.assertIn("app-secret", secret_values)
        dialog.deleteLater()

    def test_oauth_error_redacts_exact_app_secret(self):
        dialog = self._dialog()
        secret = "app-secret"

        with patch.object(dialog, "_stop_server"), patch(
            "threads_trend_hunter.ui.dialogs.QMessageBox.warning"
        ) as warning:
            dialog._error(f"OAuth failed with {secret}")

        self.assertNotIn(secret, dialog.status.text())
        self.assertIn("***", dialog.status.text())
        self.assertNotIn(secret, str(warning.call_args))
        dialog.deleteLater()

    def test_dialog_default_redirect_uri_is_canonical(self):
        dialog = self._dialog()
        self.assertEqual(dialog.redirect_uri.text(), DEFAULT_REDIRECT_URI)
        dialog.deleteLater()

    def test_browser_flow_rejects_trailing_slash_redirect_uri(self):
        dialog = self._dialog()
        dialog.redirect_uri.setText(f"{CALLBACK}/")
        with patch(
            "threads_trend_hunter.ui.dialogs.QMessageBox.warning"
        ) as warning, patch.object(QDesktopServices, "openUrl") as open_url:
            dialog._start_browser()

        warning.assert_called_once()
        open_url.assert_not_called()
        self.assertIsNone(dialog._server)
        self.assertIsNone(dialog._worker)
        dialog.deleteLater()

    def test_manual_flow_rejects_ambiguous_redirect_uri(self):
        dialog = self._dialog()
        dialog.redirect_uri.setText(f"{CALLBACK}/")
        with patch(
            "threads_trend_hunter.ui.dialogs.QMessageBox.warning"
        ) as warning:
            self.assertIsNone(dialog._prepare_manual_authorize())

        warning.assert_called_once()
        self.assertEqual(dialog._states.peek(), "")
        dialog.deleteLater()

    def test_manual_exchange_reuses_authorize_redirect_uri(self):
        dialog = self._dialog()
        url = dialog._prepare_manual_authorize()
        state = _query(url)["state"]
        dialog.redirect_uri.setText("https://example.com/other-callback")
        dialog.manual_uri.setText(f"{CALLBACK}?code=manual-1&state={state}")
        captured: list[tuple] = []

        with patch.object(
            dialog, "_start_worker", side_effect=lambda *args, **kwargs: captured.append(args)
        ):
            dialog._exchange_manual_uri()

        self.assertEqual(captured[0][4], CALLBACK)
        dialog.deleteLater()

    def test_app_secret_env_fallback_is_used_but_never_saved(self):
        from threads_trend_hunter.ui.dialogs import OAuthDialog

        dialog = OAuthDialog(self.context)
        dialog.client_id.setText("app-id")
        dialog.client_secret.clear()
        with patch.dict(os.environ, {"THREADS_APP_SECRET": "env-app-secret"}):
            with patch.object(
                self.context.secrets, "set", wraps=self.context.secrets.set
            ) as setter:
                credentials = dialog._credentials()

        self.assertEqual(credentials, ("app-id", "env-app-secret"))
        calls = [call.args for call in setter.call_args_list]
        self.assertIn(("threads_app_id", "app-id"), calls)
        self.assertFalse(
            any(name == "threads_app_secret" for name, _value in calls)
        )
        dialog.deleteLater()


if __name__ == "__main__":
    unittest.main()
