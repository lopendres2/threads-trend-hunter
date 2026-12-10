from __future__ import annotations

import tempfile
import unittest
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import func, select

from threads_trend_hunter.context import create_context
from threads_trend_hunter.integrations.demo import DEMO_PROFILE
from threads_trend_hunter.integrations.threads_api import (
    PublishResult,
    ThreadsAPI,
    ThreadsAPIError,
)
from threads_trend_hunter.models import Account, GeneratedPost, OwnPost, Publication
from threads_trend_hunter.utils import utcnow

ACCESS = "FAKE_ACCESS_TOKEN_123"


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()

    def tearDown(self) -> None:
        self.context.shutdown()
        self.tmp.cleanup()

    # ------------------------------------------------------------- accounts
    def _create_account(self, user_id: str, username: str, *, active: bool = False) -> int:
        with self.context.db.session() as session:
            account = Account(
                threads_user_id=user_id,
                username=username,
                name=username,
                is_active=active,
            )
            session.add(account)
            session.flush()
            return account.id

    def _activate_only(self, account_id: int | None) -> None:
        with self.context.db.session() as session:
            for account in session.scalars(select(Account)).all():
                account.is_active = account.id == account_id

    def _enable_real_mode(self, account_id: int) -> None:
        self.context.settings.set("demo_mode", False)
        self.context.secrets._memory["threads_access_token"] = ACCESS
        self._activate_only(account_id)

    # ---------------------------------------------------------- publication
    def _new_post(self):
        trend = self.context.trends.top_trends(1)[0]
        return self.context.generation.generate(trend.id, count=1)[0]

    def _schedule(self, post_id: int, hours: int = 1) -> Publication:
        return self.context.publishing.schedule(
            post_id, utcnow() + timedelta(hours=hours)
        )

    def _publication(self, publication_id: int) -> Publication:
        with self.context.db.session() as session:
            return session.get(Publication, publication_id)

    def _post(self, post_id: int) -> GeneratedPost:
        with self.context.db.session() as session:
            return session.get(GeneratedPost, post_id)

    def _own_posts(self, external_id: str) -> list[OwnPost]:
        with self.context.db.session() as session:
            return list(
                session.scalars(
                    select(OwnPost).where(OwnPost.external_id == external_id)
                ).all()
            )


class _FakeAPI:
    def __init__(self, media_id: str = "external-1") -> None:
        self.media_id = media_id
        self.calls: list[str] = []

    def publish_text(self, text: str) -> PublishResult:
        self.calls.append(text)
        return PublishResult(
            media_id=self.media_id,
            permalink=f"https://www.threads.com/@real/post/{self.media_id}",
            raw=None,
        )


class PublicationIsolationTests(_Fixture):
    def test_publication_for_a_while_b_is_active_is_blocked(self):
        source_id = self._create_account("account-a", "account_a")
        other_id = self._create_account("account-b", "account_b")
        self._enable_real_mode(source_id)
        post = self._new_post()
        self.assertEqual(post.account_id, source_id)
        publication = self._schedule(post.id)
        self.assertEqual(publication.account_id, source_id)

        # Switching the active account must not redirect the queued post.
        self._activate_only(other_id)
        fake = _FakeAPI()
        with patch.object(self.context.accounts, "api", return_value=fake):
            with self.assertRaises(ThreadsAPIError) as raised:
                self.context.publishing.publish_publication(publication.id)

        self.assertEqual(fake.calls, [])
        self.assertIn("Отправка запрещена", str(raised.exception))
        saved = self._publication(publication.id)
        self.assertEqual(saved.status, "failed")
        self.assertIsNone(saved.external_post_id)
        self.assertEqual(self._post(post.id).status, "failed")
        self.assertEqual(self._own_posts("external-1"), [])
        # No own post may be attached to the currently active foreign account.
        with self.context.db.session() as session:
            foreign = session.scalar(
                select(func.count(OwnPost.id)).where(OwnPost.account_id == other_id)
            )
        self.assertEqual(foreign, 0)

    def test_deleted_source_account_is_blocked(self):
        source_id = self._create_account("vanishing-account", "vanishing")
        other_id = self._create_account("surviving-account", "surviving")
        self._enable_real_mode(source_id)
        post = self._new_post()
        publication = self._schedule(post.id)

        with self.context.db.session() as session:
            session.delete(session.get(Account, source_id))
        self._activate_only(other_id)
        self.assertIsNone(self._publication(publication.id).account_id)

        fake = _FakeAPI("external-2")
        with patch.object(self.context.accounts, "api", return_value=fake):
            with self.assertRaises(ThreadsAPIError):
                self.context.publishing.publish_publication(publication.id)

        self.assertEqual(fake.calls, [])
        self.assertEqual(self._own_posts("external-2"), [])
        self.assertEqual(self._publication(publication.id).status, "failed")
        self.assertEqual(self._post(post.id).status, "failed")

    def test_publication_without_account_id_is_blocked(self):
        # No real account exists, so generation stores no account binding.
        self.context.settings.set("demo_mode", False)
        self.context.secrets._memory["threads_access_token"] = ACCESS
        post = self._new_post()
        publication = self._schedule(post.id)
        self.assertIsNone(publication.account_id)

        fake = _FakeAPI("external-3")
        with patch.object(self.context.accounts, "api", return_value=fake):
            with self.assertRaises(ThreadsAPIError):
                self.context.publishing.publish_publication(publication.id)

        self.assertEqual(fake.calls, [])
        self.assertEqual(self._publication(publication.id).status, "failed")
        self.assertEqual(self._own_posts("external-3"), [])

    def test_matching_account_publishes_once_and_binds_own_post(self):
        account_id = self._create_account("matching-account", "matching")
        self._enable_real_mode(account_id)
        post = self._new_post()
        publication = self._schedule(post.id)

        fake = _FakeAPI("external-ok")
        with patch.object(self.context.accounts, "api", return_value=fake):
            result = self.context.publishing.publish_publication(publication.id)

        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(result.status, "published")
        self.assertEqual(result.external_post_id, "external-ok")
        own = self._own_posts("external-ok")
        self.assertEqual(len(own), 1)
        self.assertEqual(own[0].account_id, account_id)
        self.assertEqual(self._post(post.id).status, "published")

    def test_active_account_must_match_stored_token_owner(self):
        source_id = self._create_account("token-owner", "token_owner")
        other_id = self._create_account("other-owner", "other_owner")
        self._enable_real_mode(source_id)
        post = self._new_post()
        publication = self._schedule(post.id)

        # Both accounts are marked active, but the most recently touched real
        # account is the one that owns the token.  A stale binding must fail.
        with self.context.db.session() as session:
            session.get(Account, source_id).updated_at = utcnow() - timedelta(days=1)
            other = session.get(Account, other_id)
            other.is_active = True
            other.updated_at = utcnow()

        fake = _FakeAPI("external-4")
        with patch.object(self.context.accounts, "api", return_value=fake):
            with self.assertRaises(ThreadsAPIError):
                self.context.publishing.publish_publication(publication.id)

        self.assertEqual(fake.calls, [])
        self.assertEqual(self._own_posts("external-4"), [])
        self.assertEqual(self._publication(publication.id).status, "failed")


class SingleActiveAccountTests(_Fixture):
    PROFILES = {
        "token-a": {"id": "acc-a", "username": "user_a", "name": "User A"},
        "token-b": {"id": "acc-b", "username": "user_b", "name": "User B"},
    }

    @contextmanager
    def _connect(self, mapping: dict[str, dict] | None = None):
        mapping = mapping or self.PROFILES

        def fake_get_me(api: ThreadsAPI) -> dict:
            return mapping[api.access_token]

        with patch.object(ThreadsAPI, "get_me", fake_get_me), patch.object(
            ThreadsAPI,
            "user_insights",
            side_effect=ThreadsAPIError("insights unavailable"),
        ), patch.object(self.context.secrets, "set"):
            yield self.context.accounts.connect_with_token

    def _accounts(self) -> list[Account]:
        with self.context.db.session() as session:
            return list(session.scalars(select(Account)).all())

    def _active_real(self) -> list[Account]:
        return [
            account
            for account in self._accounts()
            if account.is_active and account.threads_user_id != DEMO_PROFILE["id"]
        ]

    def test_connecting_second_account_keeps_only_one_real_active(self):
        with self._connect() as connect:
            connect("token-a")
            connect("token-b")

        accounts = {account.threads_user_id: account for account in self._accounts()}
        self.assertFalse(accounts["acc-a"].is_active)
        self.assertTrue(accounts["acc-b"].is_active)
        self.assertEqual([account.threads_user_id for account in self._active_real()], ["acc-b"])
        self.assertEqual(
            self.context.settings.get("threads_user_id"), "acc-b"
        )

    def test_demo_account_is_not_deactivated(self):
        with self._connect() as connect:
            connect("token-a")

        accounts = {account.threads_user_id: account for account in self._accounts()}
        self.assertIn(DEMO_PROFILE["id"], accounts)
        self.assertTrue(accounts[DEMO_PROFILE["id"]].is_active)

    def test_failed_connect_does_not_change_active_account(self):
        with self._connect() as connect:
            connect("token-a")

        with patch.object(ThreadsAPI, "get_me", side_effect=ThreadsAPIError("boom")):
            with self.assertRaises(ThreadsAPIError):
                self.context.accounts.connect_with_token("token-b")

        accounts = {account.threads_user_id: account for account in self._accounts()}
        self.assertTrue(accounts["acc-a"].is_active)
        self.assertNotIn("acc-b", accounts)
        self.assertEqual([account.threads_user_id for account in self._active_real()], ["acc-a"])
        self.assertEqual(self.context.settings.get("threads_user_id"), "acc-a")

    def test_reconnecting_existing_account_does_not_duplicate(self):
        with self._connect() as connect:
            connect("token-a")
            connect("token-b")
            connect("token-a")

        with self.context.db.session() as session:
            count_a = session.scalar(
                select(func.count(Account.id)).where(
                    Account.threads_user_id == "acc-a"
                )
            )
        self.assertEqual(count_a, 1)
        accounts = {account.threads_user_id: account for account in self._accounts()}
        self.assertTrue(accounts["acc-a"].is_active)
        self.assertFalse(accounts["acc-b"].is_active)
        self.assertEqual([account.threads_user_id for account in self._active_real()], ["acc-a"])
        self.assertEqual(self.context.settings.get("threads_user_id"), "acc-a")


if __name__ == "__main__":
    unittest.main()
