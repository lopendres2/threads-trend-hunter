from __future__ import annotations

import json
import unittest
from datetime import datetime
from pathlib import Path

from threads_trend_hunter.integrations.demo import demo_trend_items
from threads_trend_hunter.services.scoring import MAIN_TOPICS, score_post
from threads_trend_hunter.utils import parse_datetime

FIXTURE_DIR = Path(__file__).parent / "fixtures"
STAGE0_FIXTURE = FIXTURE_DIR / "demo_scores_baseline.json"
STAGE4_FIXTURE = FIXTURE_DIR / "demo_scores_baseline_stage4.json"


class DemoScoringBaselineTests(unittest.TestCase):
    """Lock demo scoring across the Stage 0 and Stage 4 formula changes."""

    def _load(self, path):
        payload = json.loads(path.read_text(encoding="utf-8"))
        now = datetime.fromisoformat(payload["now"])
        items = {item["id"]: item for item in demo_trend_items(now=now)}
        return payload, now, items

    def _score(self, item, topic_tag, now):
        return score_post(
            item["text"],
            topic_tag,
            item.get("keyword", ""),
            likes=item["likes"],
            replies=item["replies"],
            reposts=item["reposts"],
            quotes=item["quotes"],
            views=item["views"],
            published_at=parse_datetime(item["timestamp"]),
            search_rank=item["search_rank"],
            now=now,
        )

    def test_text_only_stage0_fields_still_match(self):
        payload, now, items = self._load(STAGE0_FIXTURE)

        self.assertEqual(len(items), len(payload["items"]))
        for expected in payload["items"]:
            item = items[expected["id"]]
            # Stage 4 deliberately replaced the virality formula.  Topic,
            # relevance, confidence and reasons are unaffected by it and stay
            # locked to the original Stage 0 baseline.
            result = self._score(item, "", now)
            with self.subTest(trend=expected["id"]):
                self.assertEqual(result.topic, expected["topic"])
                self.assertAlmostEqual(result.relevance, expected["relevance"], places=1)
                self.assertEqual(result.confidence, expected["confidence"])
                self.assertEqual(result.reasons, expected["reasons"])
                self.assertAlmostEqual(
                    result.trend_score,
                    round(result.virality * 0.58 + result.relevance * 0.42, 1),
                    places=1,
                )

    def test_stage4_virality_matches_baseline(self):
        payload, now, items = self._load(STAGE4_FIXTURE)

        self.assertEqual(len(items), len(payload["items"]))
        for expected in payload["items"]:
            item = items[expected["id"]]
            result = self._score(item, "", now)
            with self.subTest(trend=expected["id"]):
                self.assertAlmostEqual(result.virality, expected["virality"], places=1)
                self.assertAlmostEqual(
                    result.trend_score, expected["trend_score"], places=1
                )
                self.assertEqual(result.confidence, expected["confidence"])
                self.assertEqual(result.components, expected["components"])

    def test_stage4_virality_is_not_saturated(self):
        payload, now, items = self._load(STAGE4_FIXTURE)

        scores = [expected["virality"] for expected in payload["items"]]
        self.assertTrue(all(0.0 <= score <= 100.0 for score in scores))
        self.assertLess(sum(1 for score in scores if score >= 99.95), len(scores) // 2)
        self.assertLess(max(scores), 100.0)

    def test_topic_tag_priority_changes_only_topic_dependent_scores(self):
        payload, now, items = self._load(STAGE4_FIXTURE)

        for expected in payload["items"]:
            item = items[expected["id"]]
            tagged = self._score(item, item["topic_tag"], now)
            text_only = self._score(item, "", now)
            with self.subTest(trend=expected["id"]):
                self.assertEqual(tagged.topic, item["topic_tag"])
                self.assertEqual(tagged.virality, text_only.virality)
                self.assertAlmostEqual(
                    tagged.virality, expected["virality"], places=1
                )
                self.assertEqual(tagged.confidence, text_only.confidence)
                self.assertEqual(tagged.reasons, text_only.reasons)
                self.assertEqual(tagged.components, text_only.components)
                topic_delta = (
                    (5.0 if tagged.topic in MAIN_TOPICS else 0.0)
                    - (5.0 if text_only.topic in MAIN_TOPICS else 0.0)
                )
                self.assertAlmostEqual(
                    tagged.relevance, text_only.relevance + topic_delta, places=1
                )
                self.assertAlmostEqual(
                    tagged.trend_score,
                    round(tagged.virality * 0.58 + tagged.relevance * 0.42, 1),
                    places=1,
                )
                if tagged.topic == text_only.topic:
                    self.assertAlmostEqual(
                        tagged.trend_score, expected["trend_score"], places=1
                    )


if __name__ == "__main__":
    unittest.main()
