from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from threads_trend_hunter.context import create_context
from threads_trend_hunter.models import TrendPost, TrendSnapshot
from threads_trend_hunter.services.scoring import (
    SNAPSHOT_MAX_AGE_HOURS,
    SNAPSHOT_MIN_INTERVAL_HOURS,
    engagement_velocity,
    lifetime_velocity,
    recency_decay,
    snapshot_engagement,
    weighted_engagement,
)

NOW = datetime(2026, 12, 8, 12, 0, 0)
LATEST_METRICS = dict(likes=200, replies=20, reposts=10, quotes=0, views=2000)
PREVIOUS_METRICS = dict(likes=100, replies=10, reposts=5, quotes=0, views=1000)


def _snap(captured_at, *, likes=0, replies=0, reposts=0, views=0, quotes=0):
    return SimpleNamespace(
        captured_at=captured_at,
        likes=likes,
        replies=replies,
        reposts=reposts,
        views=views,
        quotes=quotes,
    )


def _fallback(*, now=NOW):
    return lifetime_velocity(
        **LATEST_METRICS,
        published_at=now - timedelta(hours=10),
        now=now,
    )


def _velocity(snapshots, *, now=NOW, published_at=None):
    return engagement_velocity(
        snapshots,
        **LATEST_METRICS,
        published_at=published_at if published_at is not None else now - timedelta(hours=10),
        now=now,
    )


class SnapshotVelocityTests(unittest.TestCase):
    def test_growth_uses_only_two_latest_snapshots(self):
        older = _snap(
            NOW - timedelta(hours=6),
            likes=9000,
            replies=900,
            reposts=900,
            views=90000,
        )
        previous = _snap(NOW - timedelta(hours=2), **PREVIOUS_METRICS)
        latest = _snap(NOW - timedelta(hours=1), **LATEST_METRICS)
        expected_delta = (
            weighted_engagement(200, 20, 10, 0, 2000)
            - weighted_engagement(100, 10, 5, 0, 1000)
        )
        expected = expected_delta * recency_decay(1.0)

        self.assertAlmostEqual(_velocity([older, latest, previous]), expected)
        self.assertGreater(expected, 0)

    def test_no_growth_is_zero(self):
        previous = _snap(NOW - timedelta(hours=2), **LATEST_METRICS)
        latest = _snap(NOW - timedelta(hours=1), **LATEST_METRICS)

        self.assertEqual(_velocity([previous, latest]), 0.0)
        self.assertGreater(_fallback(), 0.0)

    def test_metrics_decrease_is_clamped_to_zero(self):
        previous = _snap(NOW - timedelta(hours=2), **LATEST_METRICS)
        latest = _snap(NOW - timedelta(hours=1), **PREVIOUS_METRICS)

        self.assertEqual(_velocity([previous, latest]), 0.0)
        self.assertGreater(_fallback(), 0.0)

    def test_equal_snapshot_times_fall_back(self):
        captured = NOW - timedelta(hours=1)
        previous = _snap(captured, **PREVIOUS_METRICS)
        latest = _snap(captured, **LATEST_METRICS)

        self.assertAlmostEqual(_velocity([previous, latest]), _fallback())

    def test_interval_below_fifteen_minutes_falls_back(self):
        previous = _snap(NOW - timedelta(minutes=10), **PREVIOUS_METRICS)
        latest = _snap(NOW - timedelta(minutes=1), **LATEST_METRICS)

        self.assertAlmostEqual(_velocity([previous, latest]), _fallback())
        self.assertLess((10 - 1) / 60.0, SNAPSHOT_MIN_INTERVAL_HOURS)

    def test_stale_latest_snapshot_falls_back(self):
        previous = _snap(NOW - timedelta(hours=50), **PREVIOUS_METRICS)
        latest = _snap(NOW - timedelta(hours=49), **LATEST_METRICS)

        self.assertAlmostEqual(_velocity([previous, latest]), _fallback())
        self.assertGreater(49.0, SNAPSHOT_MAX_AGE_HOURS)

    def test_missing_history_falls_back_to_lifetime_velocity(self):
        expected = weighted_engagement(200, 20, 10, 0, 2000) / 10.0

        self.assertAlmostEqual(_velocity([]), expected)
        self.assertAlmostEqual(_velocity([]), _fallback())
        self.assertGreater(_velocity([]), 0.0)

    def test_single_snapshot_falls_back(self):
        snapshot = _snap(NOW - timedelta(hours=1), **LATEST_METRICS)

        self.assertAlmostEqual(_velocity([snapshot]), _fallback())

    def test_future_latest_snapshot_falls_back(self):
        previous = _snap(NOW - timedelta(hours=1), **PREVIOUS_METRICS)
        latest = _snap(NOW + timedelta(hours=1), **LATEST_METRICS)

        self.assertAlmostEqual(_velocity([previous, latest]), _fallback())

    def test_snapshot_order_does_not_matter(self):
        previous = _snap(NOW - timedelta(hours=2), **PREVIOUS_METRICS)
        latest = _snap(NOW - timedelta(hours=1), **LATEST_METRICS)
        expected = _velocity([previous, latest])

        self.assertAlmostEqual(_velocity([latest, previous]), expected)

    def test_recency_decay_reduces_older_velocity(self):
        previous = _snap(NOW - timedelta(hours=2), **PREVIOUS_METRICS)
        latest = _snap(NOW - timedelta(hours=1), **LATEST_METRICS)
        recent = _velocity([previous, latest])

        old_previous = _snap(NOW - timedelta(hours=25), **PREVIOUS_METRICS)
        old_latest = _snap(NOW - timedelta(hours=24), **LATEST_METRICS)
        older = _velocity([old_previous, old_latest])

        self.assertGreater(recent, older)
        self.assertEqual(recency_decay(0), 1.0)
        self.assertAlmostEqual(recency_decay(24), 0.5)
        self.assertAlmostEqual(recency_decay(48), 0.25)

    def test_snapshot_without_quotes_uses_zero_weight(self):
        snapshot = SimpleNamespace(
            captured_at=NOW,
            likes=10,
            replies=2,
            reposts=3,
            views=1000,
        )

        self.assertAlmostEqual(
            snapshot_engagement(snapshot),
            weighted_engagement(10, 2, 3, 0, 1000),
        )

    def test_aware_timestamps_match_naive_results(self):
        aware_now = NOW.replace(tzinfo=timezone.utc)
        aware_previous = _snap(
            aware_now - timedelta(hours=2), **PREVIOUS_METRICS
        )
        aware_latest = _snap(aware_now - timedelta(hours=1), **LATEST_METRICS)
        naive_previous = _snap(NOW - timedelta(hours=2), **PREVIOUS_METRICS)
        naive_latest = _snap(NOW - timedelta(hours=1), **LATEST_METRICS)

        expected = _velocity([naive_previous, naive_latest])
        actual = engagement_velocity(
            [aware_previous, aware_latest],
            **LATEST_METRICS,
            published_at=aware_now - timedelta(hours=10),
            now=aware_now,
        )
        self.assertAlmostEqual(actual, expected)

    def test_aware_now_with_naive_snapshots(self):
        aware_now = NOW.replace(tzinfo=timezone.utc)
        previous = _snap(NOW - timedelta(hours=2), **PREVIOUS_METRICS)
        latest = _snap(NOW - timedelta(hours=1), **LATEST_METRICS)

        expected = _velocity([previous, latest])
        actual = engagement_velocity(
            [previous, latest],
            **LATEST_METRICS,
            published_at=NOW - timedelta(hours=10),
            now=aware_now,
        )
        self.assertAlmostEqual(actual, expected)

    def test_mixed_aware_and_naive_snapshot_timestamps(self):
        aware_now = NOW.replace(tzinfo=timezone.utc)
        previous = _snap(aware_now - timedelta(hours=2), **PREVIOUS_METRICS)
        latest = _snap(NOW - timedelta(hours=1), **LATEST_METRICS)

        expected = _velocity(
            [
                _snap(NOW - timedelta(hours=2), **PREVIOUS_METRICS),
                _snap(NOW - timedelta(hours=1), **LATEST_METRICS),
            ]
        )
        self.assertAlmostEqual(_velocity([previous, latest]), expected)

    def test_invalid_snapshot_timestamp_is_ignored(self):
        previous = _snap(NOW - timedelta(hours=2), **PREVIOUS_METRICS)
        invalid = _snap("not-a-date", **PREVIOUS_METRICS)
        latest = _snap(NOW - timedelta(hours=1), **LATEST_METRICS)

        self.assertAlmostEqual(
            _velocity([previous, invalid, latest]),
            _velocity([previous, latest]),
        )

    def test_insufficient_valid_snapshot_history_falls_back(self):
        valid = _snap(NOW - timedelta(hours=1), **LATEST_METRICS)
        invalid = _snap("not-a-date", **PREVIOUS_METRICS)

        self.assertAlmostEqual(_velocity([valid, invalid]), _fallback())

    def test_invalid_published_at_uses_default_age(self):
        expected = weighted_engagement(200, 20, 10, 0, 2000) / 24.0

        self.assertAlmostEqual(
            engagement_velocity(
                [],
                **LATEST_METRICS,
                published_at="not-a-date",
                now=NOW,
            ),
            expected,
        )

    def test_invalid_now_uses_current_time_and_default_age(self):
        expected = weighted_engagement(200, 20, 10, 0, 2000) / 24.0

        self.assertAlmostEqual(
            engagement_velocity(
                [],
                **LATEST_METRICS,
                published_at=None,
                now="not-a-date",
            ),
            expected,
        )


class TrendServiceSnapshotVelocityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()

    def tearDown(self):
        self.context.shutdown()
        self.tmp.cleanup()

    def test_service_uses_latest_snapshots_without_quotes_column(self):
        now = datetime(2026, 12, 8, 12, 0, 0)
        with self.context.db.session() as session:
            trend = TrendPost(
                external_id="snapshot-velocity-integration",
                text="snapshot velocity",
                likes=200,
                replies=20,
                reposts=10,
                quotes=0,
                views=2000,
                published_at=now - timedelta(hours=10),
            )
            session.add(trend)
            session.flush()
            trend.snapshots.append(
                TrendSnapshot(
                    captured_at=now - timedelta(hours=2),
                    likes=100,
                    replies=10,
                    reposts=5,
                    views=1000,
                )
            )
            trend.snapshots.append(
                TrendSnapshot(
                    captured_at=now - timedelta(hours=1),
                    likes=200,
                    replies=20,
                    reposts=10,
                    views=2000,
                )
            )
            session.flush()

            expected = (
                weighted_engagement(200, 20, 10, 0, 2000)
                - weighted_engagement(100, 10, 5, 0, 1000)
            ) * recency_decay(1.0)
            self.assertAlmostEqual(
                self.context.trends.snapshot_velocity(trend, now=now), expected
            )

    def test_service_falls_back_when_history_is_missing(self):
        now = datetime(2026, 12, 8, 12, 0, 0)
        with self.context.db.session() as session:
            trend = TrendPost(
                external_id="snapshot-velocity-no-history",
                text="no snapshot history",
                likes=200,
                replies=20,
                reposts=10,
                quotes=0,
                views=2000,
                published_at=now - timedelta(hours=10),
            )
            session.add(trend)
            session.flush()

            expected = weighted_engagement(200, 20, 10, 0, 2000) / 10.0
            self.assertAlmostEqual(
                self.context.trends.snapshot_velocity(trend, now=now), expected
            )


if __name__ == "__main__":
    unittest.main()
