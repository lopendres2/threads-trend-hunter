"""Release-readiness checks: first run without keys, data paths, backup/restore."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from threads_trend_hunter.config import SecretStore, default_data_dir
from threads_trend_hunter.context import create_context
from threads_trend_hunter.models import TrendPost
from threads_trend_hunter.utils import utcnow

_SECRET_ENV = (
    "THREADS_ACCESS_TOKEN",
    "THREADS_APP_ID",
    "THREADS_APP_SECRET",
    "OPENAI_API_KEY",
    "LLM_API_KEY",
)


class ReleaseReadinessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_first_run_without_keys_creates_demo_data_and_paths(self) -> None:
        env = {name: "" for name in _SECRET_ENV}
        with (
            patch.dict(os.environ, env, clear=False),
            patch.object(SecretStore, "_keyring_value", return_value=None),
        ):
            context = create_context(self.data_dir, test_mode=True)
            try:
                self.assertTrue(context.settings.get_bool("demo_mode", True))
                context.bootstrap_demo()

                self.assertEqual(context.trends.counts()["total"], 15)
                self.assertIsNotNone(context.accounts.latest_analysis())
                self.assertEqual(context.config.data_dir, self.data_dir.resolve())
                self.assertTrue(context.config.db_path.is_file())
                self.assertTrue(context.config.log_dir.is_dir())
                self.assertTrue(context.config.backup_dir.is_dir())
                self.assertFalse(context.ai.configured)
            finally:
                context.shutdown()

    def test_tth_data_dir_overrides_default_location(self) -> None:
        custom = self.data_dir / "custom-data"
        with patch.dict(os.environ, {"TTH_DATA_DIR": str(custom)}, clear=False):
            self.assertEqual(default_data_dir(), custom.resolve())

    def test_backup_restore_roundtrip_keeps_safety_copy(self) -> None:
        context = create_context(self.data_dir, test_mode=True)
        try:
            context.bootstrap_demo()
            self.assertEqual(context.trends.counts()["total"], 15)

            backup = context.backup.create(label="release_check")
            self.assertTrue(backup.is_file())
            listed = {item["path"] for item in context.backup.list()}
            self.assertIn(backup, listed)

            with context.db.session() as session:
                session.add(
                    TrendPost(
                        external_id="release-readiness-extra",
                        source="demo",
                        text="extra trend after backup",
                        published_at=utcnow(),
                    )
                )
            self.assertEqual(context.trends.counts()["total"], 16)

            safety = context.backup.restore(backup)
            self.assertTrue(safety.is_file())
            self.assertNotEqual(safety, backup)
            self.assertIn("before_restore", safety.name)

            db_dir = context.config.db_path.parent
            self.assertFalse((db_dir / "trend_hunter.db-wal").exists())
            self.assertFalse((db_dir / "trend_hunter.db-shm").exists())
        finally:
            context.shutdown()

        reopened = create_context(self.data_dir, test_mode=True)
        try:
            self.assertEqual(reopened.trends.counts()["total"], 15)
        finally:
            reopened.shutdown()


if __name__ == "__main__":
    unittest.main()
