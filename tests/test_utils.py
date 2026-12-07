from __future__ import annotations

import unittest

from threads_trend_hunter.utils import (
    format_count,
    ngram_overlap,
    parse_datetime,
    utcnow,
)


class UtilsTests(unittest.TestCase):
    def test_parse_threads_timestamp(self):
        value = parse_datetime("2026-10-09T23:18:27+0000")
        self.assertIsNotNone(value)
        self.assertEqual(value.year, 2026)
        self.assertIsNone(value.tzinfo)

    def test_parse_bad_timestamp(self):
        self.assertIsNone(parse_datetime("definitely not a date"))

    def test_format_count(self):
        self.assertEqual(format_count(None), "—")
        self.assertEqual(format_count(999), "999")
        self.assertEqual(format_count(1500), "1.5K")
        self.assertEqual(format_count(2_000_000), "2M")

    def test_ngram_overlap_short(self):
        self.assertEqual(ngram_overlap("", "test"), 0.0)
        self.assertGreater(ngram_overlap("один два три четыре", "один два три четыре"), 0.9)

    def test_naive_utc(self):
        self.assertIsNone(utcnow().tzinfo)


if __name__ == "__main__":
    unittest.main()
