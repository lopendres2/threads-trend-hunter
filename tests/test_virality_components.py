from __future__ import annotations

import math
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from threads_trend_hunter.context import create_context
from threads_trend_hunter.models import TrendPost, TrendSnapshot
from threads_trend_hunter.services.scoring import (
    ER_MIN_VIEWS,
    ER_TARGET,
    FRESHNESS_TAU_HOURS,
    SCALE_CEIL,
    VEL_CEIL,
    VIRALITY_WEIGHTS,
    _unit,
    effective_virality_weights,
    engagement_rate,
    engagement_velocity,
    lifetime_velocity,
    log_scale,
    score_post,
    virality_breakdown,
    virality_components,
    virality_score,
    weighted_engagement,
)
from threads_trend_hunter.utils import age_hours, parse_datetime

NOW = datetime(2026, 12, 8, 12, 0, 0)
PUBLISHED = NOW - timedelta(hours=10)
METRICS = dict(likes=200, replies=20, reposts=10, quotes=2, views=2000)


def _snap(captured_at, *, likes, replies, reposts, views):
    return SimpleNamespace(
        captured_at=captured_at,
        likes=likes,
        replies=replies,
        reposts=reposts,
        views=views,
    )


def _breakdown(**overrides):
    kwargs = dict(
        **METRICS,
        published_at=PUBLISHED,
        now=NOW,
        snapshots=None,
    )
    kwargs.update(overrides)
    return virality_breakdown(**kwargs)


def _expected_scale(**overrides):
    metrics = dict(METRICS)
    metrics.update(overrides)
    weighted = weighted_engagement(
        metrics["likes"],
        metrics["replies"],
        metrics["reposts"],
        metrics["quotes"],
        metrics["views"],
    )
    return round(_unit(log_scale(weighted, SCALE_CEIL)), 4)


class ViralityComponentTests(unittest.TestCase):
    def test_all_four_components_are_reported(self):
        score, confidence, components = _breakdown()

        self.assertEqual(components["mode"], "metrics")
        self.assertEqual(components["weights"], VIRALITY_WEIGHTS)
        self.assertEqual(
            components["scale"], _expected_scale()
        )

        expected_velocity = lifetime_velocity(
            **METRICS, published_at=PUBLISHED, now=NOW
        )
        self.assertEqual(
            components["velocity"],
            round(_unit(log_scale(expected_velocity, VEL_CEIL)), 4),
        )
        self.assertEqual(
            components["freshness"],
            round(math.exp(-10.0 / FRESHNESS_TAU_HOURS), 4),
        )
        self.assertEqual(
            components["er"],
            round(engagement_rate(**METRICS) / ER_TARGET, 4),
        )

        recomputed = 100.0 * sum(
            VIRALITY_WEIGHTS[name] * components[name]
            for name in VIRALITY_WEIGHTS
        )
        self.assertAlmostEqual(score, round(recomputed, 1), places=1)
        self.assertEqual(confidence, "high")

    def test_er_is_skipped_and_weights_renormalised_below_fifty_views(self):
        score, _, components = _breakdown(views=ER_MIN_VIEWS - 1)

        self.assertIsNone(components["er"])
        self.assertNotIn("er", components["weights"])
        self.assertAlmostEqual(sum(components["weights"].values()), 1.0, places=4)
        for name in ("scale", "velocity", "freshness"):
            self.assertAlmostEqual(
                components["weights"][name],
                round(VIRALITY_WEIGHTS[name] / 0.75, 4),
                places=4,
            )

        recomputed = 100.0 * sum(
            components["weights"][name] * components[name]
            for name in components["weights"]
        )
        self.assertAlmostEqual(score, round(recomputed, 1), places=1)

    def test_er_threshold_is_inclusive_at_fifty_views(self):
        self.assertIsNone(engagement_rate(10, 1, 1, 0, 49))
        self.assertIsNotNone(engagement_rate(10, 1, 1, 0, 50))
        self.assertIsNone(_breakdown(views=49)[2]["er"])
        self.assertIsNotNone(_breakdown(views=50)[2]["er"])

    def test_non_finite_views_exclude_er(self):
        for views in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(views=views):
                self.assertIsNone(
                    engagement_rate(
                        likes=100, replies=10, reposts=5, quotes=2, views=views
                    )
                )
                score, _, components = _breakdown(views=views)

                self.assertIsNone(components["er"])
                self.assertNotIn("er", components["weights"])
                self.assertAlmostEqual(
                    sum(components["weights"].values()), 1.0, places=4
                )
                self.assertTrue(math.isfinite(score))
                self.assertGreaterEqual(score, 0.0)
                self.assertLessEqual(score, 100.0)

    def test_non_numeric_views_exclude_er(self):
        self.assertIsNone(
            engagement_rate(
                likes=100,
                replies=10,
                reposts=5,
                quotes=2,
                views="not-a-number",  # type: ignore[arg-type]
            )
        )

    def test_snapshot_velocity_replaces_lifetime_velocity(self):
        snapshots = [
            _snap(
                NOW - timedelta(hours=2),
                likes=100,
                replies=10,
                reposts=5,
                views=1000,
            ),
            _snap(
                NOW - timedelta(hours=1),
                likes=1000,
                replies=100,
                reposts=50,
                views=10000,
            ),
        ]
        _, _, components = _breakdown(snapshots=snapshots)
        _, _, lifetime_only = _breakdown()

        expected = engagement_velocity(
            snapshots, **METRICS, published_at=PUBLISHED, now=NOW
        )
        expected_component = round(_unit(log_scale(expected, VEL_CEIL)), 4)
        self.assertEqual(components["velocity"], expected_component)
        self.assertGreater(components["velocity"], lifetime_only["velocity"])
        self.assertNotEqual(components["velocity"], lifetime_only["velocity"])

    def test_lifetime_fallback_without_snapshots(self):
        _, _, components = _breakdown(snapshots=[])
        expected = lifetime_velocity(
            **METRICS, published_at=PUBLISHED, now=NOW
        )

        self.assertEqual(
            components["velocity"],
            round(_unit(log_scale(expected, VEL_CEIL)), 4),
        )

    def test_stage3_short_interval_still_falls_back(self):
        previous = _snap(
            NOW - timedelta(minutes=10),
            likes=100,
            replies=10,
            reposts=5,
            views=1000,
        )
        latest = _snap(
            NOW - timedelta(minutes=1),
            likes=2000,
            replies=200,
            reposts=100,
            views=20000,
        )
        _, _, components = _breakdown(snapshots=[previous, latest])
        expected = lifetime_velocity(
            **METRICS, published_at=PUBLISHED, now=NOW
        )

        self.assertEqual(
            components["velocity"],
            round(_unit(log_scale(expected, VEL_CEIL)), 4),
        )

    def test_old_popular_post_ranks_below_fresh_fast_growth(self):
        old = score_post(
            "Старый популярный пост",
            likes=10000,
            replies=500,
            reposts=200,
            quotes=50,
            views=200000,
            published_at=NOW - timedelta(hours=300),
            now=NOW,
        )
        fresh_snapshots = [
            _snap(
                NOW - timedelta(hours=2),
                likes=100,
                replies=10,
                reposts=5,
                views=1000,
            ),
            _snap(
                NOW - timedelta(minutes=30),
                likes=2000,
                replies=200,
                reposts=100,
                views=20000,
            ),
        ]
        fresh = score_post(
            "Свежий пост с быстрым ростом",
            likes=2000,
            replies=200,
            reposts=100,
            quotes=10,
            views=20000,
            published_at=NOW - timedelta(hours=3),
            now=NOW,
            snapshots=fresh_snapshots,
        )

        self.assertGreater(fresh.components["velocity"], old.components["velocity"])
        self.assertGreater(fresh.components["freshness"], old.components["freshness"])
        self.assertGreater(fresh.virality, old.virality)

    def test_missing_metrics_stay_low_confidence(self):
        score, confidence, components = virality_breakdown(
            likes=None,
            replies=None,
            reposts=None,
            quotes=None,
            views=None,
            published_at=PUBLISHED,
            search_rank=4,
            now=NOW,
        )

        self.assertEqual(confidence, "low")
        self.assertEqual(components["mode"], "no_metrics")
        self.assertIsNone(components["er"])
        self.assertLessEqual(score, 60.0)

    def test_scores_stay_within_zero_and_one_hundred(self):
        high, _, high_components = _breakdown(
            likes=10**9,
            replies=10**9,
            reposts=10**9,
            quotes=10**9,
            views=10**9,
            published_at=NOW,
        )
        low, _, low_components = _breakdown(
            likes=0, replies=0, reposts=0, quotes=0, views=0
        )

        self.assertEqual(high, 100.0)
        self.assertGreaterEqual(low, 0.0)
        self.assertLessEqual(low, 100.0)
        for components in (high_components, low_components):
            for name in ("scale", "velocity", "freshness"):
                self.assertGreaterEqual(components[name], 0.0)
                self.assertLessEqual(components[name], 1.0)
            if components["er"] is not None:
                self.assertGreaterEqual(components["er"], 0.0)
                self.assertLessEqual(components["er"], 1.0)

    def test_nan_and_inf_never_leak_into_score(self):
        score, _, components = _breakdown(
            likes=float("inf"),
            replies=float("nan"),
            reposts=float("inf"),
            quotes=float("nan"),
            views=float("inf"),
        )

        self.assertTrue(math.isfinite(score))
        self.assertGreaterEqual(score, 0.0)
        self.assertLessEqual(score, 100.0)
        for name in ("scale", "velocity", "freshness", "er"):
            value = components[name]
            if value is not None:
                self.assertTrue(math.isfinite(value))

    def test_trend_score_formula_is_preserved(self):
        result = score_post(
            "Вязаная сумка крючком, три вечера работы",
            likes=500,
            replies=50,
            reposts=20,
            quotes=5,
            views=5000,
            published_at=NOW - timedelta(hours=5),
            now=NOW,
        )

        self.assertEqual(
            result.trend_score,
            round(result.virality * 0.58 + result.relevance * 0.42, 1),
        )

    def test_virality_score_tuple_api_is_compatible(self):
        score, confidence = virality_score(
            **METRICS, published_at=PUBLISHED, now=NOW
        )
        breakdown_score, breakdown_confidence, _ = _breakdown()

        self.assertEqual(score, breakdown_score)
        self.assertEqual(confidence, breakdown_confidence)

    def test_components_are_present_in_score_result(self):
        result = score_post(
            "Свежий пост о вязании",
            likes=100,
            replies=10,
            reposts=5,
            quotes=1,
            views=1000,
            published_at=NOW - timedelta(hours=1),
            now=NOW,
        )

        self.assertIsInstance(result.components, dict)
        self.assertEqual(result.components["mode"], "metrics")
        self.assertEqual(set(result.components["weights"]), set(VIRALITY_WEIGHTS))


class TrendServiceViralityIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()

    def tearDown(self):
        self.context.shutdown()
        self.tmp.cleanup()

    def test_rescore_all_passes_snapshots_to_virality(self):
        with self.context.db.session() as session:
            with_snapshots = TrendPost(
                external_id="stage4-with-snapshots",
                text="Пост с историей метрик",
                likes=1000,
                replies=100,
                reposts=50,
                quotes=10,
                views=10000,
                published_at=NOW - timedelta(hours=5),
            )
            with_snapshots.snapshots.append(
                TrendSnapshot(
                    captured_at=NOW - timedelta(hours=2),
                    likes=100,
                    replies=10,
                    reposts=5,
                    views=1000,
                )
            )
            with_snapshots.snapshots.append(
                TrendSnapshot(
                    captured_at=NOW - timedelta(hours=1),
                    likes=1000,
                    replies=100,
                    reposts=50,
                    views=10000,
                )
            )
            without_snapshots = TrendPost(
                external_id="stage4-without-snapshots",
                text="Пост без истории метрик",
                likes=1000,
                replies=100,
                reposts=50,
                quotes=10,
                views=10000,
                published_at=NOW - timedelta(hours=5),
            )
            session.add_all([with_snapshots, without_snapshots])
            session.flush()
            with_id = with_snapshots.id
            without_id = without_snapshots.id

        with patch(
            "threads_trend_hunter.services.trends.utcnow", return_value=NOW
        ):
            self.context.trends._rescore_all()

        with self.context.db.session() as session:
            with_snapshots = session.get(TrendPost, with_id)
            without_snapshots = session.get(TrendPost, without_id)
            snapshots = list(with_snapshots.snapshots)

            expected_with = score_post(
                with_snapshots.text,
                with_snapshots.topic_tag,
                with_snapshots.source_keyword,
                likes=with_snapshots.likes,
                replies=with_snapshots.replies,
                reposts=with_snapshots.reposts,
                quotes=with_snapshots.quotes,
                views=with_snapshots.views,
                published_at=with_snapshots.published_at,
                search_rank=with_snapshots.search_rank,
                now=NOW,
                snapshots=snapshots,
            )
            expected_without = score_post(
                without_snapshots.text,
                without_snapshots.topic_tag,
                without_snapshots.source_keyword,
                likes=without_snapshots.likes,
                replies=without_snapshots.replies,
                reposts=without_snapshots.reposts,
                quotes=without_snapshots.quotes,
                views=without_snapshots.views,
                published_at=without_snapshots.published_at,
                search_rank=without_snapshots.search_rank,
                now=NOW,
                snapshots=[],
            )

            self.assertEqual(with_snapshots.virality_score, expected_with.virality)
            self.assertEqual(
                without_snapshots.virality_score, expected_without.virality
            )
            self.assertNotEqual(
                with_snapshots.virality_score, without_snapshots.virality_score
            )
            self.assertEqual(
                with_snapshots.trend_score,
                round(with_snapshots.virality_score * 0.58
                      + with_snapshots.relevance_score * 0.42, 1),
            )


class ComponentHelperTests(unittest.TestCase):
    def test_effective_weights_renormalise_without_er(self):
        full = effective_virality_weights(True)
        partial = effective_virality_weights(False)

        self.assertEqual(full, VIRALITY_WEIGHTS)
        self.assertNotIn("er", partial)
        self.assertAlmostEqual(sum(partial.values()), 1.0, places=6)

    def test_age_hours_is_reused_for_freshness(self):
        age = age_hours(parse_datetime(PUBLISHED), NOW)

        self.assertAlmostEqual(age, 10.0)
        self.assertEqual(
            _breakdown()[2]["freshness"],
            round(math.exp(-age / FRESHNESS_TAU_HOURS), 4),
        )


if __name__ == "__main__":
    unittest.main()
