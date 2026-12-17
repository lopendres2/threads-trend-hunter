from __future__ import annotations

import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import select

from threads_trend_hunter.config import SecretStore
from threads_trend_hunter.context import create_context
from threads_trend_hunter.integrations.demo import DEMO_PROFILE
from threads_trend_hunter.integrations.threads_api import (
    PublishResult,
    ThreadsAPI,
    ThreadsAPIError,
)
from threads_trend_hunter.models import Account, GeneratedPost, OwnPost, Publication
from threads_trend_hunter.services.rate_limits import RATE_LIMIT_UNTIL_KEY
from threads_trend_hunter.utils import local_str, utcnow

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None

TOKEN = "FAKE_ACCESS_TOKEN_123"
NEW_TOKEN = "FAKE_ACCESS_TOKEN_456"
ENV_TOKEN = "FAKE_ENV_TOKEN_789"


class _TokenFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()

    def tearDown(self) -> None:
        self.context.shutdown()
        self.tmp.cleanup()

    # ------------------------------------------------------------- accounts
    def _real_mode(
        self,
        *,
        user_id: str = "acc-a",
        expiry=None,
        token: str = TOKEN,
    ) -> int:
        self.context.settings.set("demo_mode", False)
        with self.context.db.session() as session:
            account = Account(
                threads_user_id=user_id,
                username=user_id,
                name=user_id,
                is_active=True,
                token_expires_at=expiry,
            )
            session.add(account)
            session.flush()
            account_id = account.id
        self.context.settings.set_many(
            {"threads_user_id": user_id, "threads_username": user_id}
        )
        self.context.secrets._memory["threads_access_token"] = token
        return account_id

    def _account(self, user_id: str = "acc-a") -> Account:
        with self.context.db.session() as session:
            account = session.scalar(
                select(Account).where(Account.threads_user_id == user_id)
            )
            self.assertIsNotNone(account)
            return account

    def _new_post(self) -> GeneratedPost:
        trend = self.context.trends.top_trends(1)[0]
        return self.context.generation.generate(trend.id, count=1)[0]

    def _schedule(self, post_id: int) -> Publication:
        return self.context.publishing.schedule(
            post_id, utcnow() + timedelta(hours=1)
        )

    def _connect(self, profile: dict, *, expires_at=None, token: str = TOKEN):
        with patch.object(ThreadsAPI, "get_me", return_value=profile), patch.object(
            ThreadsAPI,
            "user_insights",
            side_effect=ThreadsAPIError("insights unavailable"),
        ), patch.object(self.context.secrets, "set"):
            return self.context.accounts.connect_with_token(
                token, expires_at=expires_at
            )


class ConnectExpiryTests(_TokenFixture):
    def test_connect_with_known_expiry_stores_account_and_mirror(self):
        expires = utcnow() + timedelta(days=60)
        account = self._connect(
            {"id": "acc-a", "username": "user_a"}, expires_at=expires
        )

        stored = self._account("acc-a")
        self.assertEqual(stored.token_expires_at, expires)
        self.assertEqual(account.token_expires_at, expires)
        self.assertEqual(
            self.context.settings.get("threads_token_expires_at"),
            expires.isoformat(),
        )

    def test_connect_without_expiry_keeps_existing_expiry(self):
        expires = utcnow() + timedelta(days=30)
        self._connect({"id": "acc-a", "username": "user_a"}, expires_at=expires)

        self._connect({"id": "acc-a", "username": "user_a"})

        stored = self._account("acc-a")
        self.assertEqual(stored.token_expires_at, expires)
        self.assertEqual(
            self.context.settings.get("threads_token_expires_at"),
            expires.isoformat(),
        )

    def test_new_account_does_not_inherit_foreign_legacy_expiry(self):
        self.context.settings.set_many(
            {
                "threads_user_id": "previous-account",
                "threads_token_expires_at": (
                    utcnow() + timedelta(days=10)
                ).isoformat(),
            }
        )
        self._connect({"id": "acc-new", "username": "user_new"})

        stored = self._account("acc-new")
        self.assertIsNone(stored.token_expires_at)
        self.assertEqual(
            self.context.settings.get("threads_token_expires_at"), ""
        )

    def test_same_account_adopts_legacy_expiry_without_wiping_it(self):
        legacy = utcnow() + timedelta(days=15)
        self.context.settings.set_many(
            {
                "threads_user_id": "acc-a",
                "threads_token_expires_at": legacy.isoformat(),
            }
        )
        self._connect({"id": "acc-a", "username": "user_a"})

        stored = self._account("acc-a")
        self.assertEqual(stored.token_expires_at, legacy)


class RefreshExpiryTests(_TokenFixture):
    def test_refresh_updates_account_and_mirror(self):
        self._real_mode(expiry=utcnow() + timedelta(days=10))
        with patch.object(
            ThreadsAPI,
            "refresh_long_lived",
            return_value={"access_token": NEW_TOKEN, "expires_in": 7200},
        ) as refresh:
            self.context.accounts.refresh_token(force=True)

        refresh.assert_called_once_with(TOKEN)
        stored = self._account()
        self.assertIsNotNone(stored.token_expires_at)
        delta = stored.token_expires_at - utcnow()
        self.assertGreater(delta, timedelta(minutes=110))
        self.assertLess(delta, timedelta(minutes=130))
        self.assertEqual(
            self.context.secrets._memory["threads_access_token"], NEW_TOKEN
        )
        self.assertEqual(
            self.context.settings.get("threads_token_expires_at"),
            stored.token_expires_at.isoformat(),
        )

    def test_refresh_without_expires_in_preserves_expiry(self):
        expiry = utcnow() + timedelta(days=10)
        self._real_mode(expiry=expiry)
        with patch.object(
            ThreadsAPI,
            "refresh_long_lived",
            return_value={"access_token": NEW_TOKEN},
        ):
            self.context.accounts.refresh_token(force=True)

        self.assertEqual(self._account().token_expires_at, expiry)
        self.assertEqual(
            self.context.settings.get("threads_token_expires_at"),
            expiry.isoformat(),
        )
        self.assertEqual(
            self.context.secrets._memory["threads_access_token"], NEW_TOKEN
        )

    def test_refresh_failure_does_not_switch_account_or_token(self):
        expiry = utcnow() + timedelta(hours=2)
        account_id = self._real_mode(expiry=expiry)
        with self.context.db.session() as session:
            session.add(
                Account(
                    threads_user_id="acc-b",
                    username="acc-b",
                    is_active=False,
                )
            )
        with patch.object(
            ThreadsAPI,
            "refresh_long_lived",
            side_effect=ThreadsAPIError("refresh rejected"),
        ):
            with self.assertRaises(ThreadsAPIError):
                self.context.accounts.refresh_token(force=True)

        stored = self._account()
        self.assertEqual(stored.id, account_id)
        self.assertTrue(stored.is_active)
        self.assertEqual(stored.token_expires_at, expiry)
        self.assertEqual(
            self.context.secrets._memory["threads_access_token"], TOKEN
        )
        self.assertFalse(self._account("acc-b").is_active)


class ExpiryGateTests(_TokenFixture):
    def test_expired_token_blocks_api_and_publishing(self):
        self._real_mode(expiry=utcnow() - timedelta(hours=1))
        post = self._new_post()
        publication = self._schedule(post.id)

        self.assertFalse(self.context.accounts.has_api_access())
        with self.assertRaises(ThreadsAPIError):
            self.context.accounts.api()

        calls: list[str] = []

        class _Fake:
            def publish_text(self, text: str) -> PublishResult:
                calls.append(text)
                return PublishResult(media_id="never", permalink="")

        with patch.object(self.context.accounts, "api", return_value=_Fake()):
            with self.assertRaises(ThreadsAPIError):
                self.context.publishing.publish_publication(publication.id)

        self.assertEqual(calls, [])
        stored = self.context.publishing.get(publication.id)
        self.assertEqual(stored.status, "failed")
        self.assertIn("истёк", stored.last_error)

    def test_unknown_expiry_is_treated_as_usable(self):
        self._real_mode(expiry=None)
        self.assertTrue(self.context.accounts.has_api_access())
        self.assertTrue(self.context.accounts.needs_token_refresh())

    def test_refresh_window_uses_24_hour_margin(self):
        self._real_mode(expiry=utcnow() + timedelta(hours=48))
        self.assertFalse(self.context.accounts.needs_token_refresh())
        self.assertTrue(
            self.context.accounts.has_api_access()
        )

        with self.context.db.session() as session:
            account = session.scalar(
                select(Account).where(Account.threads_user_id == "acc-a")
            )
            account.token_expires_at = utcnow() + timedelta(hours=1)
        self.assertTrue(self.context.accounts.needs_token_refresh())


class SchedulerRefreshTests(_TokenFixture):
    def test_scheduler_skips_refresh_when_expiry_is_far(self):
        self._real_mode(expiry=utcnow() + timedelta(hours=48))
        with patch.object(ThreadsAPI, "refresh_long_lived") as refresh:
            self.context.scheduler._refresh_token()
        refresh.assert_not_called()

    def test_scheduler_refreshes_when_expiry_is_close(self):
        self._real_mode(expiry=utcnow() + timedelta(hours=1))
        with patch.object(
            ThreadsAPI,
            "refresh_long_lived",
            return_value={"access_token": NEW_TOKEN, "expires_in": 3600},
        ) as refresh:
            self.context.scheduler._refresh_token()

        refresh.assert_called_once_with(TOKEN)
        stored = self._account()
        self.assertGreater(
            stored.token_expires_at, utcnow() + timedelta(minutes=50)
        )
        self.assertEqual(
            self.context.secrets._memory["threads_access_token"], NEW_TOKEN
        )

    def test_scheduler_skips_refresh_during_rate_limit_window(self):
        expiry = utcnow() + timedelta(hours=1)
        self._real_mode(expiry=expiry)
        self.context.settings.set(
            RATE_LIMIT_UNTIL_KEY, (utcnow() + timedelta(seconds=60)).isoformat()
        )

        with patch.object(ThreadsAPI, "refresh_long_lived") as refresh:
            with self.assertLogs(
                "threads_trend_hunter.scheduler", level="INFO"
            ) as logs:
                self.context.scheduler._refresh_token()

        refresh.assert_not_called()
        self.assertEqual(
            self.context.secrets._memory["threads_access_token"], TOKEN
        )
        stored = self._account()
        self.assertEqual(stored.token_expires_at, expiry)
        self.assertTrue(stored.is_active)
        output = "\n".join(logs.output)
        self.assertIn("приостановлено", output.lower())
        self.assertNotIn("не удалось", output.lower())

    def test_scheduler_refreshes_without_rate_limit_window(self):
        self._real_mode(expiry=utcnow() + timedelta(hours=1))
        self.context.settings.set(RATE_LIMIT_UNTIL_KEY, "")

        with patch.object(
            ThreadsAPI,
            "refresh_long_lived",
            return_value={"access_token": NEW_TOKEN, "expires_in": 3600},
        ) as refresh:
            self.context.scheduler._refresh_token()

        refresh.assert_called_once_with(TOKEN)
        self.assertEqual(
            self.context.secrets._memory["threads_access_token"], NEW_TOKEN
        )

    def test_scheduler_refreshes_after_rate_limit_window_expires(self):
        self._real_mode(expiry=utcnow() + timedelta(hours=1))
        self.context.settings.set(
            RATE_LIMIT_UNTIL_KEY, (utcnow() - timedelta(seconds=1)).isoformat()
        )

        with patch.object(
            ThreadsAPI,
            "refresh_long_lived",
            return_value={"access_token": NEW_TOKEN, "expires_in": 3600},
        ) as refresh:
            self.context.scheduler._refresh_token()

        refresh.assert_called_once_with(TOKEN)
        self.assertEqual(
            self.context.secrets._memory["threads_access_token"], NEW_TOKEN
        )
        self.assertGreater(
            self._account().token_expires_at,
            utcnow() + timedelta(minutes=50),
        )

    def test_scheduler_refreshes_when_expiry_is_unknown(self):
        self._real_mode(expiry=None)
        with patch.object(
            ThreadsAPI,
            "refresh_long_lived",
            return_value={"access_token": NEW_TOKEN, "expires_in": 3600},
        ) as refresh:
            self.context.scheduler._refresh_token()

        refresh.assert_called_once_with(TOKEN)
        self.assertIsNotNone(self._account().token_expires_at)

    def test_scheduler_does_nothing_in_demo_mode(self):
        self.context.secrets._memory["threads_access_token"] = TOKEN
        with patch.object(ThreadsAPI, "refresh_long_lived") as refresh:
            self.context.scheduler._refresh_token()
        refresh.assert_not_called()


class _AuthErrorAPI:
    def __init__(self) -> None:
        self.calls = 0

    def publish_text(self, text: str):  # noqa: ANN201
        self.calls += 1
        raise ThreadsAPIError(
            "Invalid OAuth access token.",
            status_code=401,
            error_code=190,
        )


class _NetworkErrorAPI:
    def __init__(self) -> None:
        self.calls = 0

    def publish_text(self, text: str):  # noqa: ANN201
        self.calls += 1
        raise ConnectionError("connection reset")


class PublishSafetyTests(_TokenFixture):
    def test_401_does_not_trigger_refresh_loop_or_republish(self):
        self._real_mode(expiry=utcnow() + timedelta(days=5))
        post = self._new_post()
        publication = self._schedule(post.id)
        fake = _AuthErrorAPI()

        with patch.object(
            self.context.accounts, "api", return_value=fake
        ), patch.object(ThreadsAPI, "refresh_long_lived") as refresh:
            with self.assertRaises(ThreadsAPIError):
                self.context.publishing.publish_publication(publication.id)
            refresh.assert_not_called()

        self.assertEqual(fake.calls, 1)
        self.assertEqual(
            self.context.publishing.get(publication.id).status, "failed"
        )
        # A failed publication must never be picked up for an automatic retry.
        self.context.publishing.process_due(now=utcnow() + timedelta(days=1))
        self.assertEqual(fake.calls, 1)

    def test_ambiguous_network_error_is_not_retried(self):
        self._real_mode(expiry=utcnow() + timedelta(days=5))
        post = self._new_post()
        publication = self._schedule(post.id)
        fake = _NetworkErrorAPI()

        with patch.object(self.context.accounts, "api", return_value=fake):
            with self.assertRaises(ConnectionError):
                self.context.publishing.publish_publication(publication.id)

        self.assertEqual(fake.calls, 1)
        self.assertEqual(
            self.context.publishing.get(publication.id).status, "failed"
        )
        self.context.publishing.process_due(now=utcnow() + timedelta(days=1))
        self.assertEqual(fake.calls, 1)
        with self.context.db.session() as session:
            own = session.scalar(
                select(OwnPost).where(OwnPost.external_id == "never")
            )
        self.assertIsNone(own)


class SecretPriorityTests(unittest.TestCase):
    def _store(self, *, memory: str | None = None) -> SecretStore:
        store = SecretStore()
        store._keyring = None  # keep the real OS keyring out of tests
        if memory is not None:
            store._memory["threads_access_token"] = memory
        return store

    def test_stored_token_wins_over_env(self):
        with patch.dict(os.environ, {"THREADS_ACCESS_TOKEN": ENV_TOKEN}):
            store = self._store(memory=TOKEN)
            self.assertEqual(store.get("threads_access_token"), TOKEN)
            self.assertEqual(store.source("threads_access_token"), "memory")
            self.assertTrue(store.env_is_shadowed("threads_access_token"))

    def test_env_is_used_only_as_fallback(self):
        with patch.dict(os.environ, {"THREADS_ACCESS_TOKEN": ENV_TOKEN}):
            store = self._store()
            self.assertEqual(store.get("threads_access_token"), ENV_TOKEN)
            self.assertEqual(store.source("threads_access_token"), "env")
            self.assertFalse(store.env_is_shadowed("threads_access_token"))

    def test_connect_does_not_mix_connected_account_with_env_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            context = create_context(Path(tmp), test_mode=True)
            try:
                context.bootstrap_demo()
                context.secrets._keyring = None
                with patch.dict(
                    os.environ, {"THREADS_ACCESS_TOKEN": ENV_TOKEN}
                ), patch.object(
                    ThreadsAPI,
                    "get_me",
                    return_value={"id": "acc-b", "username": "user_b"},
                ), patch.object(
                    ThreadsAPI,
                    "user_insights",
                    side_effect=ThreadsAPIError("insights unavailable"),
                ):
                    context.accounts.connect_with_token(TOKEN)

                self.assertEqual(
                    context.secrets.get("threads_access_token"), TOKEN
                )
                self.assertEqual(
                    context.secrets.source("threads_access_token"), "memory"
                )
                self.assertEqual(
                    context.accounts.active_account().threads_user_id, "acc-b"
                )
            finally:
                context.shutdown()


class DisconnectEnvTests(_TokenFixture):
    def test_disconnect_keeps_env_token_and_clears_account_expiry(self):
        expiry = utcnow() + timedelta(days=5)
        self._real_mode(expiry=expiry)
        self.context.secrets._keyring = None
        with patch.dict(os.environ, {"THREADS_ACCESS_TOKEN": ENV_TOKEN}):
            self.context.accounts.disconnect()

            self.assertEqual(
                os.environ["THREADS_ACCESS_TOKEN"], ENV_TOKEN
            )
            self.assertEqual(
                self.context.secrets.get("threads_access_token"), ENV_TOKEN
            )
            self.assertEqual(
                self.context.secrets.source("threads_access_token"), "env"
            )

        stored = self._account()
        self.assertFalse(stored.is_active)
        self.assertIsNone(stored.token_expires_at)
        self.assertTrue(self.context.settings.get_bool("demo_mode", True))
        self.assertEqual(
            self.context.settings.get("threads_token_expires_at"), ""
        )
        demo = self._account(DEMO_PROFILE["id"])
        self.assertTrue(demo.is_active)


@unittest.skipIf(QApplication is None, "PySide6 is not installed")
class TokenUIRedactionTests(_TokenFixture):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_settings_show_account_expiry(self):
        from threads_trend_hunter.ui.pages.settings import SettingsPage
        from threads_trend_hunter.ui.widgets import AppSignals

        expiry = utcnow() + timedelta(days=5)
        self._real_mode(expiry=expiry)
        self.context.secrets._keyring = None
        page = SettingsPage(self.context, AppSignals())
        page.refresh()

        text = page.connection_detail.text()
        self.assertIn(
            local_str(expiry, "%d.%m.%Y %H:%M"), text
        )
        self.assertIn("токен:", text)
        page.deleteLater()

    def test_settings_show_env_token_source(self):
        from threads_trend_hunter.ui.pages.settings import SettingsPage
        from threads_trend_hunter.ui.widgets import AppSignals

        self.context.secrets._keyring = None
        with patch.dict(os.environ, {"THREADS_ACCESS_TOKEN": ENV_TOKEN}):
            page = SettingsPage(self.context, AppSignals())
            page.refresh()
            text = (
                page.connection_status.text()
                + " "
                + page.connection_detail.text()
            )
        self.assertIn("ENV", text)
        self.assertIn("THREADS_ACCESS_TOKEN", text)
        page.deleteLater()

    def test_oauth_connect_persists_expiry(self):
        from threads_trend_hunter.ui.dialogs import OAuthDialog

        self.context.secrets._keyring = None
        dialog = OAuthDialog(self.context)
        with patch.object(
            ThreadsAPI,
            "exchange_code",
            return_value={"access_token": "SHORT_TOKEN"},
        ), patch.object(
            ThreadsAPI,
            "exchange_long_lived",
            return_value={"access_token": TOKEN, "expires_in": 86400},
        ), patch.object(
            ThreadsAPI,
            "get_me",
            return_value={"id": "acc-oauth", "username": "oauth_user"},
        ), patch.object(
            ThreadsAPI,
            "user_insights",
            side_effect=ThreadsAPIError("insights unavailable"),
        ):
            token = dialog._exchange(
                "AUTH_CODE", "app-id", "app-secret", "http://127.0.0.1/cb"
            )

        self.assertEqual(token, TOKEN)
        account = self._account("acc-oauth")
        self.assertIsNotNone(account.token_expires_at)
        delta = account.token_expires_at - utcnow()
        self.assertGreater(delta, timedelta(hours=23))
        self.assertLess(delta, timedelta(hours=25))
        self.assertEqual(
            self.context.settings.get("threads_token_expires_at"),
            account.token_expires_at.isoformat(),
        )
        dialog.deleteLater()


if __name__ == "__main__":
    unittest.main()
