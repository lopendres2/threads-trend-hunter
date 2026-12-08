from __future__ import annotations

import json
import unittest
from datetime import datetime
from pathlib import Path

from threads_trend_hunter.integrations.demo import demo_trend_items
from threads_trend_hunter.services.scoring import MAIN_TOPICS, score_post
from threads_trend_hunter.utils import parse_datetime

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "demo_scores_baseline.json"


class DemoScoringBaselineTests(unittest.TestCase):
    """Lock the pre-Stage-1 scoring output for the 15 synthetic demo posts."""

    def _load(self):
        payload = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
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

    def test_text_only_scores_match_stage0_baseline(self):
        payload, now, items = self._load()

        self.assertEqual(len(items), len(payload["items"]))
        for expected in payload["items"]:
            item = items[expected["id"]]
            # topic_tag priority is covered separately; keep this fixture as a
            # pure regression lock for the text-based scoring formulas.
            result = self._score(item, "", now)
            with self.subTest(trend=expected["id"]):
                self.assertEqual(result.topic, expected["topic"])
                self.assertAlmostEqual(result.relevance, expected["relevance"], places=1)
                self.assertAlmostEqual(result.virality, expected["virality"], places=1)
                self.assertAlmostEqual(result.trend_score, expected["trend_score"], places=1)
                self.assertEqual(result.confidence, expected["confidence"])
                self.assertEqual(result.reasons, expected["reasons"])

    def test_topic_tag_priority_changes_only_topic_dependent_scores(self):
        payload, now, items = self._load()

        for expected in payload["items"]:
            item = items[expected["id"]]
            tagged = self._score(item, item["topic_tag"], now)
            text_only = self._score(item, "", now)
            with self.subTest(trend=expected["id"]):
                self.assertEqual(tagged.topic, item["topic_tag"])
                self.assertEqual(tagged.virality, text_only.virality)
                self.assertEqual(tagged.confidence, text_only.confidence)
                self.assertEqual(tagged.reasons, text_only.reasons)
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
                    # Posts whose tag matches the heuristic keep the full
                    # Stage 0 baseline unchanged.
                    self.assertAlmostEqual(
                        tagged.relevance, expected["relevance"], places=1
                    )
                    self.assertAlmostEqual(
                        tagged.trend_score, expected["trend_score"], places=1
                    )


if __name__ == "__main__":
    unittest.main()
