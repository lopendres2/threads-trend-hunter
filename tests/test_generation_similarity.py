from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from threads_trend_hunter.services.ai import AIService, heuristic_variants
from threads_trend_hunter.utils import ngram_overlap


class _Settings:
    def get(self, key, default=None):
        return default


class _Secrets:
    def get(self, name):
        return "test-key" if name == "openai_api_key" else None


def _trend(text: str, topic: str = "сумки"):
    return SimpleNamespace(
        text=text,
        topic=topic,
        ai_notes="",
        likes=1,
        replies=2,
        reposts=3,
        views=100,
        search_rank=1,
    )


class GenerationSimilarityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ai = AIService(_Settings(), _Secrets())

    def _generate(self, source: str, variants: list[dict], *, count: int = 3):
        trend = _trend(source)
        with patch.object(
            self.ai, "_chat_json", return_value={"variants": variants}
        ), patch(
            "threads_trend_hunter.services.ai.heuristic_variants",
            return_value=[],
        ):
            return trend, self.ai.generate_variants(trend, None, count=count)

    def test_near_duplicate_ai_variants_do_not_pass_together(self):
        source = (
            "Исходный пост про то, как мастер вяжет сумку и показывает "
            "процесс создания."
        )
        first = (
            "Сегодня я закончила вязаную сумку и показываю процесс создания. "
            "Что думаете?"
        )
        almost_same = (
            "Сегодня я закончила вязаную сумку и показываю процесс создания. "
            "А вы что думаете?"
        )
        different = (
            "Осенью хочется укутаться в свитер и пить чай с корицей. "
            "Любите осень?"
        )

        _, result = self._generate(
            source,
            [{"text": first}, {"text": almost_same}, {"text": different}],
        )

        texts = [variant.text for variant in result]
        self.assertIn(first, texts)
        self.assertNotIn(almost_same, texts)
        self.assertEqual(len(texts), len(set(texts)))

    def test_distinct_ai_variants_are_kept(self):
        source = "Исходный пост о вязании и осенних планах мастера."
        variants = [
            {"text": "Хочу связать большой свитер с косами к первым холодам."},
            {"text": "Показываю закулисье: сколько пряжи уходит на одну сумку."},
            {"text": "Небольшая история о том, как я выбирала цвет для новой вещи."},
        ]

        _, result = self._generate(source, variants)

        self.assertEqual(len(result), 3)
        self.assertEqual(len({variant.text for variant in result}), 3)

    def test_source_similarity_filters_variant(self):
        source = (
            "Сегодня показываю новую вязаную сумку из мягкой пряжи и "
            "рассказываю о процессе."
        )
        variant = (
            "Осенью хочется укутаться в свитер и пить чай с корицей. "
            "Любите осень?"
        )

        _, result = self._generate(
            source,
            [{"text": source}, {"text": variant}],
            count=2,
        )

        self.assertEqual([item.text for item in result], [variant])

    def test_originality_matches_source_overlap(self):
        source = (
            "Сегодня показываю новую вязаную сумку из мягкой пряжи и "
            "рассказываю о процессе."
        )
        text = "Совсем другой текст про спицы, пряжу и планы на зимнюю коллекцию."

        _, result = self._generate(source, [{"text": text}], count=1)

        self.assertEqual(len(result), 1)
        expected = round(1 - ngram_overlap(text, source), 3)
        self.assertAlmostEqual(result[0].originality, expected, places=3)

    def test_fallback_originality_is_computed_and_texts_are_unique(self):
        trend = _trend(
            "Пост о пряже, спицах и планах на новую коллекцию вязаных вещей."
        )

        result = heuristic_variants(trend, None, count=5)

        self.assertEqual(len(result), 5)
        self.assertEqual(len({item.text for item in result}), 5)
        for item in result:
            expected = round(1 - ngram_overlap(item.text, trend.text), 3)
            self.assertAlmostEqual(item.originality, expected, places=3)

    def test_fallback_skips_text_matching_source(self):
        neutral = _trend("Пост о пряже, спицах и планах на новую коллекцию.")
        fallback = heuristic_variants(neutral, None, count=5)
        source_text = fallback[0].text

        result = heuristic_variants(_trend(source_text), None, count=5)

        self.assertNotIn(source_text, [item.text for item in result])
        self.assertEqual(len({item.text for item in result}), len(result))

    def test_fewer_unique_variants_returned_when_all_are_similar(self):
        source = "Исходный пост о вязаной сумке и осеннем сезоне."
        first = (
            "Сегодня я закончила вязаную сумку и показываю процесс создания. "
            "Что думаете?"
        )
        almost_same = (
            "Сегодня я закончила вязаную сумку и показываю процесс создания. "
            "А вы что думаете?"
        )

        _, result = self._generate(
            source,
            [{"text": first}, {"text": almost_same}],
            count=3,
        )

        self.assertLess(len(result), 3)
        self.assertEqual([variant.text for variant in result], [first])

    def test_short_text_similarity_is_graded(self):
        source = "Сумка почти готова"
        close = "Сумка почти готова к отправке"
        different = "Свитер связан за вечер"

        _, result = self._generate(
            source,
            [{"text": close}, {"text": different}],
            count=2,
        )

        self.assertEqual([item.text for item in result], [different])


if __name__ == "__main__":
    unittest.main()
