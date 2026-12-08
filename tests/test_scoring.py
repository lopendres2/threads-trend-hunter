from __future__ import annotations

import unittest

from threads_trend_hunter.services.scoring import (
    classify_format,
    classify_topic,
    score_post,
)
from threads_trend_hunter.utils import ngram_overlap, utcnow


class ScoringTests(unittest.TestCase):
    def test_topic_classification_prefers_bags(self):
        self.assertEqual(
            classify_topic("Связала вязаную сумку крючком за три вечера"), "сумки"
        )
        self.assertEqual(classify_topic("Мой свитер спицами наконец готов"), "одежда")
        self.assertEqual(classify_topic("Просто мысли о жизни"), "другое")

    def test_known_topic_tag_overrides_heuristic(self):
        self.assertEqual(
            classify_topic("Связала вязаную сумку крючком за три вечера", "продажи"),
            "продажи",
        )
        self.assertEqual(
            classify_topic("Мой свитер спицами наконец готов", "вязание"), "вязание"
        )

    def test_topic_tag_is_normalized(self):
        self.assertEqual(
            classify_topic("Связала вязаную сумку крючком", "  ВЯЗАНИЕ  "), "вязание"
        )

    def test_unknown_topic_tag_falls_back_to_text(self):
        self.assertEqual(
            classify_topic("Связала вязаную сумку крючком", "неизвестный-тег"),
            "сумки",
        )

    def test_empty_topic_tag_falls_back_to_text(self):
        self.assertEqual(classify_topic("Мой свитер спицами наконец готов", ""), "одежда")
        self.assertEqual(
            classify_topic("Мой свитер спицами наконец готов", "   "), "одежда"
        )

    def test_missing_topic_tag_falls_back_to_text(self):
        self.assertEqual(classify_topic("Просто мысли о жизни"), "другое")

    def test_topic_tag_priority_keeps_non_topic_scores(self):
        text = "Связала вязаную сумку крючком: три вечера, две примерки"
        metrics = {
            "likes": 100,
            "replies": 10,
            "reposts": 5,
            "quotes": 2,
            "views": 1000,
            "published_at": utcnow(),
        }
        tagged = score_post(text, "продажи", **metrics)
        text_only = score_post(text, "", **metrics)
        self.assertEqual(tagged.topic, "продажи")
        self.assertEqual(text_only.topic, "сумки")
        self.assertEqual(tagged.virality, text_only.virality)
        self.assertEqual(tagged.confidence, text_only.confidence)
        self.assertEqual(tagged.reasons, text_only.reasons)

    def test_relevance_knitting_beats_unrelated(self):
        knitting = score_post(
            "Показываю вязаную сумку крючком: три вечера, две примерки. А вы что вяжете?",
            published_at=utcnow(),
        )
        unrelated = score_post(
            "Купил новый телефон и сравниваю камеры", published_at=utcnow()
        )
        self.assertGreater(knitting.relevance, unrelated.relevance)
        self.assertGreater(knitting.trend_score, unrelated.trend_score)

    def test_engagement_and_velocity_raise_score(self):
        low = score_post(
            "Вязание крючком — мой способ замедлиться",
            likes=10,
            replies=1,
            reposts=0,
            published_at=utcnow(),
        )
        high = score_post(
            "Вязание крючком — мой способ замедлиться",
            likes=8000,
            replies=400,
            reposts=200,
            published_at=utcnow(),
        )
        self.assertGreater(high.virality, low.virality)
        self.assertGreater(high.trend_score, low.trend_score)

    def test_missing_metrics_low_confidence(self):
        result = score_post(
            "Публичный пост без счётчиков",
            published_at=utcnow(),
            search_rank=4,
        )
        self.assertEqual(result.confidence, "low")
        self.assertLessEqual(result.virality, 60)

    def test_format_classification(self):
        self.assertEqual(classify_format("А вы тоже вяжете ночью?"), "вопрос / диалог")
        self.assertEqual(
            classify_format("Показываю процесс: распустила и начала заново"),
            "процесс / закулисье",
        )

    def test_ngram_overlap(self):
        original = "Связала сумку за три вечера и теперь не могу остановиться"
        copy = "Связала сумку за три вечера и теперь не могу остановиться"
        fresh = "Ношу свою новую сумку каждый день, хотя вязала её неделю"
        self.assertGreater(ngram_overlap(original, copy), 0.9)
        self.assertLess(ngram_overlap(original, fresh), 0.3)


if __name__ == "__main__":
    unittest.main()
