from __future__ import annotations

import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests
from sqlalchemy import select
from urllib3.exceptions import MaxRetryError, NewConnectionError

from threads_trend_hunter.context import create_context
from threads_trend_hunter.integrations.threads_api import (
    ThreadsAPI,
    ThreadsAPIError,
    redact_secrets,
)
from threads_trend_hunter.models import Account, GeneratedPost, Publication, SyncRun
from threads_trend_hunter.utils import utcnow
from datetime import timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None

ACCESS = "FAKE_ACCESS_TOKEN_123"
REFRESH = "FAKE_REFRESH_TOKEN_456"


def _connection_error(url: str) -> requests.exceptions.ConnectionError:
    """Build a real urllib3-backed ConnectionError without any network access."""
    reason = NewConnectionError(None, "connection refused")
    error = MaxRetryError(None, url, reason=reason)
    return requests.exceptions.ConnectionError(error)


class _RaisingSession:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc
        self.calls: list[tuple] = []

    def request(self, method, url, **kwargs):  # noqa: ANN001
        self.calls.append((method, url, kwargs))
        raise self.exc

    def post(self, url, **kwargs):  # noqa: ANN001
        self.calls.append(("POST", url, kwargs))
        raise self.exc

    def get(self, url, **kwargs):  # noqa: ANN001
        self.calls.append(("GET", url, kwargs))
        raise self.exc


class _Response:
    def __init__(self, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class _StaticSession:
    def __init__(self, response: _Response) -> None:
        self.response = response

    def request(self, method, url, **kwargs):  # noqa: ANN001
        return self.response

    def post(self, url, **kwargs):  # noqa: ANN001
        return self.response

    def get(self, url, **kwargs):  # noqa: ANN001
        return self.response


class _RecordingSession:
    def __init__(self, response: _Response | None = None) -> None:
        self.response = response or _Response(
            200, {"access_token": "NEW_LONG_TOKEN_123"}
        )
        self.calls: list[dict] = []

    def post(self, url, **kwargs):  # noqa: ANN001
        self.calls.append(
            {
                "method": "POST",
                "url": url,
                "params": dict(kwargs.get("params") or {}),
                "data": dict(kwargs.get("data") or {}),
                "headers": dict(kwargs.get("headers") or {}),
            }
        )
        return self.response

    def get(self, url, **kwargs):  # noqa: ANN001
        self.calls.append(
            {
                "method": "GET",
                "url": url,
                "params": dict(kwargs.get("params") or {}),
                "data": dict(kwargs.get("data") or {}),
                "headers": dict(kwargs.get("headers") or {}),
            }
        )
        return self.response


class RedactionUnitTests(unittest.TestCase):
    def test_query_tokens_and_codes_are_redacted(self):
        text = (
            "GET /me?access_token=FAKE_ACCESS_TOKEN_123&refresh_token="
            "FAKE_REFRESH_TOKEN_456&code=AUTH_CODE_VALUE&fields=id"
        )
        safe = redact_secrets(text)

        self.assertNotIn(ACCESS, safe)
        self.assertNotIn(REFRESH, safe)
        self.assertNotIn("AUTH_CODE_VALUE", safe)
        self.assertIn("access_token=***", safe)
        self.assertIn("refresh_token=***", safe)
        self.assertIn("fields=id", safe)

    def test_explicit_secret_values_are_redacted(self):
        safe = redact_secrets(f"raw {ACCESS} and {REFRESH}", ACCESS, REFRESH)

        self.assertNotIn(ACCESS, safe)
        self.assertNotIn(REFRESH, safe)
        self.assertIn("***", safe)

    def test_error_code_is_not_redacted(self):
        # ``\\bcode=`` must not match inside ``error_code=``.
        self.assertEqual(redact_secrets("error_code=190"), "error_code=190")

    def test_plain_error_message_is_preserved(self):
        self.assertEqual(
            redact_secrets("Invalid OAuth access token."),
            "Invalid OAuth access token.",
        )

    def test_bearer_and_json_secrets_are_redacted(self):
        text = (
            f"Authorization: Bearer {ACCESS} "
            f'{{"client_secret": "{REFRESH}", "error_code": 190}}'
        )
        safe = redact_secrets(text)

        self.assertNotIn(ACCESS, safe)
        self.assertNotIn(REFRESH, safe)
        self.assertIn("Bearer ***", safe)
        self.assertIn('"client_secret": "***"', safe)
        self.assertIn('"error_code": 190', safe)


class ThreadsAPIErrorRedactionTests(unittest.TestCase):
    def test_connection_error_redacts_token_and_keeps_type(self):
        url = f"/v1.0/me?fields=id&access_token={ACCESS}"
        api = ThreadsAPI(ACCESS, "1", session=_RaisingSession(_connection_error(url)))

        with self.assertRaises(ThreadsAPIError) as caught:
            api.get_me()

        message = str(caught.exception)
        self.assertNotIn(ACCESS, message)
        self.assertNotIn(REFRESH, message)
        self.assertIn("ConnectionError", message)
        self.assertIsNone(caught.exception.__cause__)
        self.assertTrue(caught.exception.__suppress_context__)

    def test_request_http_error_redacts_token(self):
        exc = requests.HTTPError(f"400 for url: /me?access_token={ACCESS}")
        api = ThreadsAPI(ACCESS, "1", session=_RaisingSession(exc))

        with self.assertRaises(ThreadsAPIError) as caught:
            api.get_me()

        message = str(caught.exception)
        self.assertNotIn(ACCESS, message)
        self.assertIn("HTTPError", message)

    def test_api_http_error_redacts_message_and_payload(self):
        payload = {
            "error": {
                "message": (
                    "Invalid token for request "
                    f"/me?access_token={ACCESS}&refresh_token={REFRESH}"
                ),
                "code": 190,
            }
        }
        api = ThreadsAPI(ACCESS, "1", session=_StaticSession(_Response(400, payload)))

        with self.assertRaises(ThreadsAPIError) as caught:
            api.get_me()

        message = str(caught.exception)
        self.assertNotIn(ACCESS, message)
        self.assertNotIn(REFRESH, message)
        # Useful diagnostics survive: human message, status and code.
        self.assertIn("Invalid token", message)
        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(caught.exception.error_code, 190)
        self.assertNotIn(ACCESS, str(caught.exception.payload))
        self.assertNotIn(REFRESH, str(caught.exception.payload))

    def test_wait_for_container_error_redacts_access_token(self):
        api = ThreadsAPI(ACCESS, "1")
        payload = {
            "status": "ERROR",
            "error_message": f"container failed for token {ACCESS}",
        }

        with patch.object(api, "_get", return_value=payload):
            with self.assertRaises(ThreadsAPIError) as caught:
                api.wait_for_container("container-1", attempts=1, delay=0)

        message = str(caught.exception)
        self.assertNotIn(ACCESS, message)
        self.assertIn("container failed", message)
        self.assertIn("***", message)

    def test_exchange_code_error_redacts_code_and_secret(self):
        url = f"/oauth/access_token?code=AUTH_CODE&client_secret={ACCESS}"
        exc = _connection_error(url)

        with self.assertRaises(ThreadsAPIError) as caught:
            ThreadsAPI.exchange_code(
                "AUTH_CODE", "app-id", ACCESS, "http://127.0.0.1/cb",
                session=_RaisingSession(exc),
            )

        message = str(caught.exception)
        self.assertNotIn(ACCESS, message)
        self.assertNotIn("AUTH_CODE", message)
        self.assertIn("ConnectionError", message)
        self.assertIn("обменять код", message)
        self.assertIsNone(caught.exception.__cause__)

    def test_exchange_long_lived_error_redacts_short_token_and_secret(self):
        url = f"/access_token?access_token={ACCESS}&client_secret={REFRESH}"
        exc = _connection_error(url)

        with self.assertRaises(ThreadsAPIError) as caught:
            ThreadsAPI.exchange_long_lived(
                ACCESS, REFRESH, session=_RaisingSession(exc)
            )

        message = str(caught.exception)
        self.assertNotIn(ACCESS, message)
        self.assertNotIn(REFRESH, message)
        self.assertIn("долгоживущий токен", message)

    def test_refresh_error_redacts_long_lived_token(self):
        url = f"/refresh_access_token?access_token={REFRESH}"
        exc = _connection_error(url)

        with self.assertRaises(ThreadsAPIError) as caught:
            ThreadsAPI.refresh_long_lived(REFRESH, session=_RaisingSession(exc))

        message = str(caught.exception)
        self.assertNotIn(REFRESH, message)
        self.assertNotIn(ACCESS, message)
        self.assertIn("обновить токен", message)
        self.assertIn("ConnectionError", message)

    def test_token_exchange_requests_keep_secrets_out_of_url(self):
        long_session = _RecordingSession()
        ThreadsAPI.exchange_long_lived(
            ACCESS, REFRESH, session=long_session
        )
        long_call = long_session.calls[0]
        self.assertEqual(long_call["method"], "POST")
        self.assertNotIn(ACCESS, long_call["url"])
        self.assertNotIn(REFRESH, long_call["url"])
        self.assertNotIn("access_token", long_call["params"])
        self.assertNotIn("client_secret", long_call["params"])
        self.assertEqual(long_call["data"]["access_token"], ACCESS)
        self.assertEqual(long_call["data"]["client_secret"], REFRESH)

        refresh_session = _RecordingSession()
        ThreadsAPI.refresh_long_lived(REFRESH, session=refresh_session)
        refresh_call = refresh_session.calls[0]
        self.assertEqual(refresh_call["method"], "POST")
        self.assertNotIn(REFRESH, refresh_call["url"])
        self.assertNotIn("access_token", refresh_call["params"])
        self.assertEqual(refresh_call["data"]["access_token"], REFRESH)

    def test_global_log_filter_redacts_query_and_bearer_secrets(self):
        from threads_trend_hunter.logging_setup import RedactingFilter

        record = logging.LogRecord(
            "threads_trend_hunter.test",
            logging.ERROR,
            __file__,
            1,
            f"failed /me?access_token={ACCESS}&code=AUTH_CODE Bearer {REFRESH}",
            (),
            None,
        )
        self.assertTrue(RedactingFilter().filter(record))
        message = record.getMessage()
        self.assertNotIn(ACCESS, message)
        self.assertNotIn(REFRESH, message)
        self.assertNotIn("AUTH_CODE", message)
        self.assertIn("access_token=***", message)


class _FailOnPostsAPI:
    def get_own_posts(self, **_kwargs):
        raise _connection_error(f"/v1.0/me/threads?access_token={ACCESS}")


class _FailOnPublishAPI:
    def publish_text(self, _text):
        raise _connection_error(f"/v1.0/me/threads_publish?access_token={ACCESS}")


class TokenLeakPersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()
        self.context.settings.set("demo_mode", False)
        self.context.secrets._memory["threads_access_token"] = ACCESS
        with self.context.db.session() as session:
            account = Account(
                threads_user_id="real-leak-test",
                username="leak_test",
                name="leak_test",
                is_active=True,
            )
            session.add(account)
            session.flush()
            self.account_id = account.id

    def tearDown(self) -> None:
        self.context.shutdown()
        self.tmp.cleanup()

    def _capture_message(self) -> str:
        with self.context.db.session() as session:
            run = session.scalars(
                select(SyncRun)
                .where(SyncRun.run_type == "own_posts")
                .order_by(SyncRun.id.desc())
            ).first()
            return run.message if run else ""

    def test_sync_run_message_redacts_token(self):
        with patch.object(
            self.context.accounts, "api", return_value=_FailOnPostsAPI()
        ):
            with self.assertRaises(requests.exceptions.ConnectionError):
                self.context.accounts.sync_own_posts(limit=5)

        message = self._capture_message()
        self.assertNotIn(ACCESS, message)
        self.assertNotIn(REFRESH, message)
        self.assertIn("ConnectionError", message)

    def test_publication_last_error_redacts_token(self):
        trend = self.context.trends.top_trends(1)[0]
        post = self.context.generation.generate(trend.id, count=1)[0]
        publication = self.context.publishing.schedule(
            post.id, utcnow() + timedelta(hours=1)
        )

        with patch.object(
            self.context.accounts, "api", return_value=_FailOnPublishAPI()
        ):
            with self.assertRaises(requests.exceptions.ConnectionError):
                self.context.publishing.publish_publication(publication.id)

        with self.context.db.session() as session:
            saved = session.get(Publication, publication.id)
            stored_post = session.get(GeneratedPost, post.id)
            last_error = saved.last_error
            post_status = stored_post.status

        self.assertNotIn(ACCESS, last_error)
        self.assertNotIn(REFRESH, last_error)
        self.assertIn("ConnectionError", last_error)
        self.assertEqual(post_status, "failed")

    def test_scheduler_logs_do_not_contain_token(self):
        exc = _connection_error(f"/refresh_access_token?access_token={ACCESS}")
        with patch.object(self.context.accounts, "refresh_token", side_effect=exc):
            with self.assertLogs("threads_trend_hunter", level="DEBUG") as captured:
                self.context.scheduler._refresh_token()

        output = "\n".join(captured.output)
        self.assertNotIn(ACCESS, output)
        self.assertNotIn(REFRESH, output)
        self.assertIn("ConnectionError", output)

    def test_sync_account_logs_do_not_contain_token(self):
        exc = _connection_error(f"/v1.0/me?access_token={ACCESS}")
        with patch.object(self.context.accounts, "sync_profile", side_effect=exc):
            with self.assertLogs("threads_trend_hunter", level="DEBUG") as captured:
                self.context.scheduler._sync_account()

        output = "\n".join(captured.output)
        self.assertNotIn(ACCESS, output)
        self.assertNotIn(REFRESH, output)
        self.assertIn("ConnectionError", output)

    def test_backup_logs_do_not_contain_token(self):
        openai_key = "FAKE_OPENAI_KEY_789"
        self.context.secrets._memory["openai_api_key"] = openai_key
        exc = RuntimeError(f"backup failed for token {ACCESS} and key {openai_key}")
        with patch.object(self.context.backup, "create", side_effect=exc):
            with self.assertLogs("threads_trend_hunter", level="ERROR") as captured:
                self.context.scheduler._backup()

        output = "\n".join(captured.output)
        self.assertNotIn(ACCESS, output)
        self.assertNotIn(REFRESH, output)
        self.assertNotIn(openai_key, output)
        self.assertIn("backup failed", output)
        self.assertIn("резервного копирования", output)


@unittest.skipIf(QApplication is None, "PySide6 is not installed")
class DialogErrorRedactionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()

    def tearDown(self) -> None:
        self.context.shutdown()
        self.tmp.cleanup()

    def test_dialog_status_message_redacts_tokens(self):
        from threads_trend_hunter.ui.dialogs import OAuthDialog

        dialog = OAuthDialog(self.context)
        message = (
            f"Не удалось: url /me?access_token={ACCESS}"
            f"&refresh_token={REFRESH} (Invalid OAuth access token.)"
        )
        with patch("threads_trend_hunter.ui.dialogs.QMessageBox.warning"):
            dialog._error(message)

        shown = dialog.status.text()
        self.assertNotIn(ACCESS, shown)
        self.assertNotIn(REFRESH, shown)
        self.assertIn("Invalid OAuth access token.", shown)
        dialog.deleteLater()


if __name__ == "__main__":
    unittest.main()
