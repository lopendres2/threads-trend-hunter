from __future__ import annotations

import json
import unittest
from datetime import datetime
from pathlib import Path

from threads_trend_hunter.integrations.demo import demo_trend_items
from threads_trend_hunter.services.scoring import score_post
from threads_trend_hunter.utils import parse_datetime

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "demo_scores_baseline.json"


class DemoScoringBaselineTests(unittest.TestCase):
    """Lock the pre-Stage-1 scoring output for the 15 synthetic demo posts."""

    def test_demo_scores_match_stage0_baseline(self):
        payload = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        now = datetime.fromisoformat(payload["now"])
        items = {item["id"]: item for item in demo_trend_items(now=now)}

        self.assertEqual(len(items), len(payload["items"]))
        for expected in payload["items"]:
            item = items[expected["id"]]
            result = score_post(
                item["text"],
                item.get("topic_tag", ""),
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
            with self.subTest(trend=expected["id"]):
                self.assertEqual(result.topic, expected["topic"])
                self.assertAlmostEqual(result.relevance, expected["relevance"], places=1)
                self.assertAlmostEqual(result.virality, expected["virality"], places=1)
                self.assertAlmostEqual(result.trend_score, expected["trend_score"], places=1)
                self.assertEqual(result.confidence, expected["confidence"])
                self.assertEqual(result.reasons, expected["reasons"])


if __name__ == "__main__":
    unittest.main()
