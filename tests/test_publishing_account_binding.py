from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import func, select

from threads_trend_hunter.context import create_context
from threads_trend_hunter.integrations.threads_api import PublishResult, ThreadsAPIError
from threads_trend_hunter.models import Account, GeneratedPost, OwnPost, Publication
from threads_trend_hunter.utils import utcnow


class _PublishingFixture:
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()

    def tearDown(self) -> None:
        self.context.shutdown()
        self.tmp.cleanup()

    def _create_account(self, user_id: str, username: str) -> int:
        with self.context.db.session() as session:
            account = Account(
                threads_user_id=user_id,
                username=username,
                name=username,
                is_active=True,
            )
            session.add(account)
            session.flush()
            return account.id

    def _activate_only(self, account_id: int) -> None:
        with self.context.db.session() as session:
            for account in session.scalars(select(Account)).all():
                account.is_active = account.id == account_id

    def _new_post(self):
        trend = self.context.trends.top_trends(1)[0]
        return self.context.generation.generate(trend.id, count=3)[0]

    def _stored_publication(self, publication_id: int) -> Publication:
        with self.context.db.session() as session:
            return session.get(Publication, publication_id)

    def _stored_post(self, post_id: int) -> GeneratedPost:
        with self.context.db.session() as session:
            return session.get(GeneratedPost, post_id)


class _FakeAPI:
    def __init__(self, media_id: str) -> None:
        self.media_id = media_id
        self.calls = 0

    def publish_text(self, text: str) -> PublishResult:
        self.calls += 1
        return PublishResult(
            media_id=self.media_id,
            permalink=f"https://www.threads.com/@real/post/{self.media_id}",
            raw=None,
        )


class OwnPostAccountBindingTests(_PublishingFixture, unittest.TestCase):
    def _prepare_publication(self, source_id: int):
        self.context.settings.set("demo_mode", False)
        self.context.secrets._memory["threads_access_token"] = "test-token"
        self._activate_only(source_id)
        post = self._new_post()
        self.assertEqual(post.account_id, source_id)
        publication = self.context.publishing.schedule(
            post.id, utcnow() + timedelta(hours=1)
        )
        self.assertEqual(publication.account_id, source_id)
        return post, publication

    def test_publishing_for_other_active_account_is_blocked(self):
        source_id = self._create_account("source-account", "source_master")
        other_id = self._create_account("other-account", "other_master")
        post, publication = self._prepare_publication(source_id)
        fake = _FakeAPI("external-1")

        # The user switches to another account before the publication finishes.
        self._activate_only(other_id)
        with patch.object(self.context.accounts, "api", return_value=fake):
            with self.assertRaises(ThreadsAPIError):
                self.context.publishing.publish_publication(publication.id)
            self.assertEqual(fake.calls, 0)

        with self.context.db.session() as session:
            own = session.scalar(
                select(OwnPost).where(OwnPost.external_id == "external-1")
            )
            self.assertIsNone(own)
            foreign = session.scalar(
                select(OwnPost).where(
                    OwnPost.account_id == other_id,
                    OwnPost.external_id == "external-1",
                )
            )
            self.assertIsNone(foreign)
        self.assertEqual(self._stored_publication(publication.id).status, "failed")
        self.assertEqual(self._stored_post(post.id).status, "failed")

    def test_matching_account_publishes_and_binds_own_post(self):
        source_id = self._create_account("source-account", "source_master")
        post, publication = self._prepare_publication(source_id)
        fake = _FakeAPI("external-ok")

        with patch.object(self.context.accounts, "api", return_value=fake):
            self.context.publishing.publish_publication(publication.id)

        self.assertEqual(fake.calls, 1)
        with self.context.db.session() as session:
            own = session.scalar(
                select(OwnPost).where(OwnPost.external_id == "external-ok")
            )
            self.assertIsNotNone(own)
            self.assertEqual(own.account_id, source_id)
        self.assertEqual(self._stored_publication(publication.id).status, "published")

    def test_deleted_source_account_blocks_publishing(self):
        source_id = self._create_account("vanishing-account", "vanishing_master")
        other_id = self._create_account("surviving-account", "surviving_master")
        post, publication = self._prepare_publication(source_id)
        fake = _FakeAPI("external-2")

        # The source account is removed between scheduling and publishing.
        with self.context.db.session() as session:
            session.delete(session.get(Account, source_id))
        self._activate_only(other_id)

        moved = self._stored_publication(publication.id)
        self.assertIsNone(moved.account_id)

        with patch.object(self.context.accounts, "api", return_value=fake):
            with self.assertRaises(ThreadsAPIError):
                self.context.publishing.publish_publication(publication.id)
            self.assertEqual(fake.calls, 0)

        with self.context.db.session() as session:
            total = session.scalar(
                select(func.count(OwnPost.id)).where(
                    OwnPost.external_id == "external-2"
                )
            )
            self.assertEqual(total, 0)
            for_other = session.scalar(
                select(OwnPost).where(
                    OwnPost.account_id == other_id,
                    OwnPost.external_id == "external-2",
                )
            )
            self.assertIsNone(for_other)
        self.assertEqual(self._stored_publication(publication.id).status, "failed")
        self.assertEqual(self._stored_post(post.id).status, "failed")


class RejectedRescheduleTests(_PublishingFixture, unittest.TestCase):
    def test_rejected_post_cannot_be_rescheduled(self):
        post = self._new_post()
        publication = self.context.publishing.schedule(
            post.id, utcnow() + timedelta(hours=1)
        )
        self.context.generation.reject(post.id)

        with self.assertRaises(ValueError):
            self.context.publishing.reschedule(
                publication.id, utcnow() + timedelta(hours=2)
            )

        self.assertEqual(self._stored_post(post.id).status, "rejected")
        self.assertEqual(self._stored_publication(publication.id).status, "cancelled")

    def test_rejected_post_with_failed_publication_is_not_resurrected(self):
        post = self._new_post()
        publication = self.context.publishing.schedule(
            post.id, utcnow() + timedelta(hours=1)
        )
        # Reproduce the pre-existing state that used to be resurrected:
        # a failed publication whose generated post was later rejected.
        with self.context.db.session() as session:
            session.get(Publication, publication.id).status = "failed"
            session.get(GeneratedPost, post.id).status = "rejected"

        with self.assertRaises(ValueError):
            self.context.publishing.reschedule(
                publication.id, utcnow() + timedelta(hours=2)
            )

        self.assertEqual(self._stored_post(post.id).status, "rejected")
        self.assertNotIn(
            self._stored_publication(publication.id).status,
            {"scheduled", "awaiting_approval"},
        )

        # Even a due run must not bring the rejected post back into the queue.
        self.context.publishing.process_due(now=utcnow() + timedelta(days=1))
        self.assertEqual(self._stored_post(post.id).status, "rejected")
        self.assertNotIn(
            self._stored_publication(publication.id).status,
            {"scheduled", "awaiting_approval"},
        )

    def test_failed_post_can_still_be_rescheduled(self):
        post = self._new_post()
        publication = self.context.publishing.schedule(
            post.id, utcnow() + timedelta(hours=1)
        )
        with self.context.db.session() as session:
            session.get(Publication, publication.id).status = "failed"
            session.get(GeneratedPost, post.id).status = "failed"

        moved = self.context.publishing.reschedule(
            publication.id, utcnow() + timedelta(hours=2)
        )

        self.assertEqual(moved.status, "scheduled")
        self.assertEqual(self._stored_post(post.id).status, "scheduled")


class QueueAccountIsolationTests(_PublishingFixture, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.context.settings.set("auto_publish_enabled", True)

    def _schedule_due(self):
        post = self._new_post()
        publication = self.context.publishing.schedule(
            post.id,
            utcnow() - timedelta(minutes=1),
            requires_manual_approval=False,
        )
        return post, publication

    def _own_posts_for(self, external_id: str) -> list[OwnPost]:
        with self.context.db.session() as session:
            return list(
                session.scalars(
                    select(OwnPost).where(OwnPost.external_id == external_id)
                ).all()
            )

    def test_demo_publication_is_not_sent_after_switch_to_real_account(self):
        post, publication = self._schedule_due()
        real_id = self._create_account("real-account", "real_master")
        self.context.secrets._memory["threads_access_token"] = "test-token"
        self.context.settings.set("demo_mode", False)
        self._activate_only(real_id)
        fake = _FakeAPI("wrong-account-demo")

        with patch.object(self.context.accounts, "api", return_value=fake):
            result = self.context.publishing.process_due(
                now=utcnow() + timedelta(hours=1)
            )

        self.assertEqual(fake.calls, 0)
        self.assertEqual(result, {"awaiting": 0, "published": 0, "failed": 0})
        self.assertEqual(self._stored_publication(publication.id).status, "scheduled")
        self.assertEqual(self._stored_post(post.id).status, "scheduled")
        self.assertEqual(self._own_posts_for("wrong-account-demo"), [])

    def test_real_publication_is_not_sent_after_switch_to_demo(self):
        real_id = self._create_account("real-account", "real_master")
        self.context.secrets._memory["threads_access_token"] = "test-token"
        self.context.settings.set("demo_mode", False)
        self._activate_only(real_id)
        post, publication = self._schedule_due()

        self.context.settings.set("demo_mode", True)
        fake = _FakeAPI("wrong-account-real")
        with patch.object(self.context.accounts, "api", return_value=fake):
            result = self.context.publishing.process_due(
                now=utcnow() + timedelta(hours=1)
            )

        self.assertEqual(fake.calls, 0)
        self.assertEqual(result, {"awaiting": 0, "published": 0, "failed": 0})
        self.assertEqual(self._stored_publication(publication.id).status, "scheduled")
        self.assertEqual(self._stored_post(post.id).status, "scheduled")
        self.assertEqual(self._own_posts_for("wrong-account-real"), [])

    def test_publication_waits_for_its_deactivated_source_account(self):
        source_id = self._create_account("source-account", "source_master")
        other_id = self._create_account("other-account", "other_master")
        self.context.secrets._memory["threads_access_token"] = "test-token"
        self.context.settings.set("demo_mode", False)
        self._activate_only(source_id)
        post, publication = self._schedule_due()

        self._activate_only(other_id)
        fake = _FakeAPI("wrong-account-inactive")
        with patch.object(self.context.accounts, "api", return_value=fake):
            skipped = self.context.publishing.process_due(
                now=utcnow() + timedelta(hours=1)
            )
        self.assertEqual(fake.calls, 0)
        self.assertEqual(skipped["published"], 0)
        self.assertEqual(self._stored_publication(publication.id).status, "scheduled")

        self._activate_only(source_id)
        with patch.object(self.context.accounts, "api", return_value=fake):
            resumed = self.context.publishing.process_due(
                now=utcnow() + timedelta(hours=1)
            )

        self.assertEqual(fake.calls, 1)
        self.assertEqual(resumed["published"], 1)
        self.assertEqual(self._stored_publication(publication.id).status, "published")
        self.assertEqual(self._stored_post(post.id).status, "published")
        own = self._own_posts_for("wrong-account-inactive")
        self.assertEqual(len(own), 1)
        self.assertEqual(own[0].account_id, source_id)

    def test_publication_with_deleted_source_account_stays_scheduled(self):
        source_id = self._create_account("vanishing-account", "vanishing_master")
        other_id = self._create_account("surviving-account", "surviving_master")
        self.context.secrets._memory["threads_access_token"] = "test-token"
        self.context.settings.set("demo_mode", False)
        self._activate_only(source_id)
        post, publication = self._schedule_due()

        with self.context.db.session() as session:
            session.delete(session.get(Account, source_id))
        self._activate_only(other_id)
        fake = _FakeAPI("wrong-account-deleted")

        with patch.object(self.context.accounts, "api", return_value=fake):
            result = self.context.publishing.process_due(
                now=utcnow() + timedelta(hours=1)
            )

        self.assertEqual(fake.calls, 0)
        self.assertEqual(result["published"], 0)
        stored = self._stored_publication(publication.id)
        self.assertIsNone(stored.account_id)
        self.assertEqual(stored.status, "scheduled")
        self.assertEqual(self._stored_post(post.id).status, "scheduled")
        self.assertEqual(self._own_posts_for("wrong-account-deleted"), [])

    def test_uncertain_and_published_publications_are_untouched(self):
        uncertain_post, uncertain_publication = self._schedule_due()
        published_post, published_publication = self._schedule_due()
        with self.context.db.session() as session:
            session.get(Publication, uncertain_publication.id).status = "uncertain"
            session.get(GeneratedPost, uncertain_post.id).status = "uncertain"
            session.get(Publication, published_publication.id).status = "published"
            session.get(GeneratedPost, published_post.id).status = "published"

        fake = _FakeAPI("must-not-send")
        with patch.object(self.context.accounts, "api", return_value=fake):
            result = self.context.publishing.process_due(
                now=utcnow() + timedelta(hours=1)
            )

        self.assertEqual(fake.calls, 0)
        self.assertEqual(result["published"], 0)
        self.assertEqual(self._stored_publication(uncertain_publication.id).status, "uncertain")
        self.assertEqual(self._stored_post(uncertain_post.id).status, "uncertain")
        self.assertEqual(self._stored_publication(published_publication.id).status, "published")
        self.assertEqual(self._stored_post(published_post.id).status, "published")
        self.assertEqual(self._own_posts_for("must-not-send"), [])


if __name__ == "__main__":
    unittest.main()
