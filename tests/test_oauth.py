from __future__ import annotations

import unittest

from threads_trend_hunter.integrations.oauth import (
    OAuthCallback,
    parse_callback_url,
    validate_state,
)


class OAuthStateTests(unittest.TestCase):
    def test_missing_state_is_rejected(self):
        with self.assertRaises(RuntimeError):
            validate_state(OAuthCallback(code="code"), "expected-state")

    def test_wrong_state_is_rejected(self):
        with self.assertRaises(RuntimeError):
            validate_state(
                OAuthCallback(code="code", state="wrong-state"), "expected-state"
            )

    def test_matching_state_is_accepted(self):
        validate_state(
            OAuthCallback(code="code", state="expected-state"), "expected-state"
        )

    def test_empty_expected_state_is_rejected(self):
        with self.assertRaises(RuntimeError):
            validate_state(OAuthCallback(code="code", state=""), "")

    def test_parse_callback_keeps_state(self):
        callback = parse_callback_url(
            "http://127.0.0.1:8765/callback?code=abc&state=xyz#_"
        )
        self.assertEqual(callback.code, "abc")
        self.assertEqual(callback.state, "xyz")


if __name__ == "__main__":
    unittest.main()
