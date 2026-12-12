from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import select

from threads_trend_hunter.config import SecretStoreError
from threads_trend_hunter.context import create_context
from threads_trend_hunter.integrations.demo import DEMO_PROFILE
from threads_trend_hunter.integrations.threads_api import ThreadsAPI, ThreadsAPIError
from threads_trend_hunter.models import Account, GeneratedPost, Publication
from threads_trend_hunter.utils import utcnow


class StabilizationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()

    def tearDown(self) -> None:
        self.context.shutdown()
        self.tmp.cleanup()

    def test_recover_stale_updates_linked_generated_post(self):
        trend = self.context.trends.top_trends(1)[0]
        post = self.context.generation.generate(trend.id, count=3)[0]
        publication = self.context.publishing.schedule(
            post.id, utcnow() + timedelta(hours=1)
        )

        stale_at = utcnow() - timedelta(minutes=30)
        with self.context.db.session() as session:
            stored_publication = session.get(Publication, publication.id)
            stored_publication.status = "publishing"
            stored_publication.updated_at = stale_at
            stored_post = session.get(GeneratedPost, post.id)
            stored_post.status = "publishing"
            stored_post.updated_at = stale_at

        recovered = self.context.publishing.recover_stale(older_than_minutes=20)

        self.assertEqual(recovered, 1)
        with self.context.db.session() as session:
            stored_publication = session.get(Publication, publication.id)
            stored_post = session.get(GeneratedPost, post.id)
            self.assertEqual(stored_publication.status, "uncertain")
            self.assertIn("прервана", stored_publication.last_error)
            self.assertIn("Проверьте публикацию", stored_publication.last_error)
            self.assertEqual(stored_post.status, "uncertain")

    def test_disconnect_creates_active_demo_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            context = create_context(Path(tmp), test_mode=True)
            try:
                with context.db.session() as session:
                    session.add(
                        Account(
                            threads_user_id="real_user",
                            username="real_user",
                            is_active=True,
                        )
                    )
                context.settings.set("demo_mode", False)
                self.assertEqual(
                    context.accounts.active_account().threads_user_id, "real_user"
                )

                context.accounts.disconnect()

                self.assertTrue(context.settings.get_bool("demo_mode", True))
                active = context.accounts.active_account()
                self.assertIsNotNone(active)
                self.assertEqual(active.threads_user_id, DEMO_PROFILE["id"])
                with context.db.session() as session:
                    real = session.scalar(
                        select(Account).where(Account.threads_user_id == "real_user")
                    )
                    self.assertFalse(real.is_active)
            finally:
                context.shutdown()

    def test_active_account_ignores_inactive_real_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            context = create_context(Path(tmp), test_mode=True)
            try:
                with context.db.session() as session:
                    session.add(
                        Account(
                            threads_user_id="inactive_real",
                            username="inactive_real",
                            is_active=False,
                        )
                    )
                context.settings.set("demo_mode", True)
                self.assertIsNone(context.accounts.active_account())
            finally:
                context.shutdown()

    def test_connect_surfaces_keyring_warning_and_keeps_session_token(self):
        warning = "Системное хранилище ключей недоступно"

        def failing_set(name, value):
            self.context.secrets._memory[name] = value
            self.context.secrets.last_write_warning = warning
            raise SecretStoreError(warning)

        with patch.object(
            ThreadsAPI,
            "get_me",
            return_value={
                "id": "real_user",
                "username": "real_user",
                "name": "Real User",
            },
        ), patch.object(
            ThreadsAPI,
            "user_insights",
            side_effect=ThreadsAPIError("insights unavailable"),
        ), patch.object(self.context.secrets, "set", side_effect=failing_set):
            account = self.context.accounts.connect_with_token("secret-token")

        self.assertEqual(account.threads_user_id, "real_user")
        self.assertEqual(self.context.accounts.last_secret_warning, warning)
        self.assertEqual(
            self.context.secrets._memory["threads_access_token"], "secret-token"
        )

    def test_connect_clears_previous_keyring_warning(self):
        self.context.accounts.last_secret_warning = "старое предупреждение"
        with patch.object(
            ThreadsAPI,
            "get_me",
            return_value={
                "id": "real_user",
                "username": "real_user",
                "name": "Real User",
            },
        ), patch.object(
            ThreadsAPI,
            "user_insights",
            side_effect=ThreadsAPIError("insights unavailable"),
        ), patch.object(self.context.secrets, "set"):
            self.context.accounts.connect_with_token("secret-token")

        self.assertEqual(self.context.accounts.last_secret_warning, "")

    def test_publish_rejects_demo_publication_in_real_mode(self):
        trend = self.context.trends.top_trends(1)[0]
        post = self.context.generation.generate(trend.id, count=3)[0]
        publication = self.context.publishing.schedule(
            post.id, utcnow() + timedelta(hours=1)
        )
        self.assertEqual(publication.source, "demo")
        self.context.settings.set("demo_mode", False)

        with patch(
            "threads_trend_hunter.services.publishing.demo_publish"
        ) as demo_publish:
            with self.assertRaises(ThreadsAPIError) as raised:
                self.context.publishing.publish_publication(publication.id)

        self.assertIn("Режим публикации изменился", str(raised.exception))
        demo_publish.assert_not_called()
        saved = self.context.publishing.get(publication.id)
        self.assertEqual(saved.status, "failed")
        self.assertIsNone(saved.external_post_id)
        with self.context.db.session() as session:
            self.assertEqual(session.get(GeneratedPost, post.id).status, "failed")

    def test_publish_rejects_real_publication_in_demo_mode(self):
        self.context.settings.set("demo_mode", False)
        trend = self.context.trends.top_trends(1)[0]
        post = self.context.generation.generate(trend.id, count=3)[0]
        publication = self.context.publishing.schedule(
            post.id, utcnow() + timedelta(hours=1)
        )
        self.assertEqual(publication.source, "threads_api")
        self.context.settings.set("demo_mode", True)

        with self.assertRaises(ThreadsAPIError):
            self.context.publishing.publish_publication(publication.id)

        saved = self.context.publishing.get(publication.id)
        self.assertEqual(saved.status, "failed")
        self.assertIsNone(saved.external_post_id)

    def test_reschedule_applies_current_mode_to_source(self):
        trend = self.context.trends.top_trends(1)[0]
        post = self.context.generation.generate(trend.id, count=3)[0]
        publication = self.context.publishing.schedule(
            post.id, utcnow() + timedelta(hours=1)
        )
        self.assertEqual(publication.source, "demo")
        self.context.settings.set("demo_mode", False)

        moved = self.context.publishing.reschedule(
            publication.id, utcnow() + timedelta(hours=2)
        )

        self.assertEqual(moved.status, "scheduled")
        self.assertEqual(moved.source, "threads_api")


if __name__ == "__main__":
    unittest.main()
