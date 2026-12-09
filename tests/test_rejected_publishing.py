from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from threads_trend_hunter.context import create_context
from threads_trend_hunter.models import GeneratedPost, Publication
from threads_trend_hunter.utils import utcnow


class RejectedPublishingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()

    def tearDown(self) -> None:
        self.context.shutdown()
        self.tmp.cleanup()

    def _new_post(self):
        trend = self.context.trends.top_trends(1)[0]
        return self.context.generation.generate(trend.id, count=3)[0]

    def _stored_post(self, post_id: int) -> GeneratedPost:
        with self.context.db.session() as session:
            return session.get(GeneratedPost, post_id)

    def _stored_publication(self, publication_id: int) -> Publication:
        with self.context.db.session() as session:
            return session.get(Publication, publication_id)

    def test_reject_cancels_awaiting_publication(self):
        post = self._new_post()
        publication = self.context.publishing.schedule(
            post.id, utcnow() - timedelta(minutes=1)
        )
        result = self.context.publishing.process_due()
        self.assertEqual(result["awaiting"], 1)
        self.assertEqual(self._stored_publication(publication.id).status, "awaiting_approval")

        self.context.generation.reject(post.id)

        self.assertEqual(self._stored_post(post.id).status, "rejected")
        self.assertEqual(self._stored_publication(publication.id).status, "cancelled")

    def test_reject_cancels_scheduled_publication(self):
        post = self._new_post()
        publication = self.context.publishing.schedule(
            post.id, utcnow() + timedelta(hours=1)
        )
        self.assertEqual(self._stored_publication(publication.id).status, "scheduled")

        self.context.generation.reject(post.id)

        self.assertEqual(self._stored_post(post.id).status, "rejected")
        self.assertEqual(self._stored_publication(publication.id).status, "cancelled")

    def test_publish_now_blocks_rejected_post(self):
        post = self._new_post()
        self.context.generation.reject(post.id)

        with patch(
            "threads_trend_hunter.services.publishing.demo_publish"
        ) as demo_publish:
            with self.assertRaises(ValueError):
                self.context.publishing.publish_now(post.id)

        demo_publish.assert_not_called()
        self.assertIsNone(self.context.publishing.for_generated_post(post.id))

    def test_process_due_skips_rejected_post_with_stale_publication_status(self):
        self.context.settings.set("auto_publish_enabled", True)
        post = self._new_post()
        publication = self.context.publishing.schedule(
            post.id,
            utcnow() - timedelta(minutes=1),
            requires_manual_approval=False,
        )
        with self.context.db.session() as session:
            stored_post = session.get(GeneratedPost, post.id)
            stored_post.status = "rejected"

        with patch(
            "threads_trend_hunter.services.publishing.demo_publish"
        ) as demo_publish:
            result = self.context.publishing.process_due()

        self.assertEqual(result["published"], 0)
        self.assertEqual(result["failed"], 0)
        demo_publish.assert_not_called()
        self.assertEqual(self._stored_publication(publication.id).status, "cancelled")
        self.assertEqual(self._stored_post(post.id).status, "rejected")

    def test_approve_blocks_rejected_post_with_stale_awaiting_status(self):
        post = self._new_post()
        publication = self.context.publishing.schedule(
            post.id, utcnow() - timedelta(minutes=1)
        )
        self.assertEqual(self.context.publishing.process_due()["awaiting"], 1)
        with self.context.db.session() as session:
            stored_post = session.get(GeneratedPost, post.id)
            stored_post.status = "rejected"

        with self.assertRaises(ValueError):
            self.context.publishing.approve(publication.id)

        self.assertEqual(self._stored_publication(publication.id).status, "awaiting_approval")
        self.assertEqual(self._stored_post(post.id).status, "rejected")

    def test_approved_publication_still_works(self):
        self.context.settings.set("auto_publish_enabled", True)
        post = self._new_post()
        publication = self.context.publishing.schedule(
            post.id,
            utcnow() - timedelta(minutes=1),
            requires_manual_approval=False,
        )

        result = self.context.publishing.process_due()

        self.assertEqual(result["published"], 1)
        self.assertEqual(self._stored_publication(publication.id).status, "published")
        self.assertEqual(self._stored_post(post.id).status, "published")

    def test_reject_keeps_published_publication(self):
        post = self._new_post()
        publication = self.context.publishing.publish_now(post.id)

        self.context.generation.reject(post.id)

        self.assertEqual(self._stored_publication(publication.id).status, "published")

    def test_reject_keeps_cancelled_publication(self):
        post = self._new_post()
        publication = self.context.publishing.schedule(
            post.id, utcnow() + timedelta(hours=1)
        )
        self.context.publishing.cancel(publication.id)

        self.context.generation.reject(post.id)

        self.assertEqual(self._stored_publication(publication.id).status, "cancelled")


if __name__ == "__main__":
    unittest.main()
