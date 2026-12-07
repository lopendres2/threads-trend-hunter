from __future__ import annotations

import os
import time
import unittest
from datetime import datetime, timedelta, timezone

from threads_trend_hunter.integrations.threads_api import ThreadsAPI


class FakeResponse:
    status_code = 200

    def json(self):
        return {"data": []}


class FakeSession:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def request(self, method, url, params=None, data=None, timeout=None, **kwargs):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "params": dict(params or {}),
                "data": dict(data or {}),
            }
        )
        return FakeResponse()


class ThreadsAPITimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/Moscow"
        if hasattr(time, "tzset"):
            time.tzset()

    def tearDown(self) -> None:
        if self._old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._old_tz
        if hasattr(time, "tzset"):
            time.tzset()

    def test_list_own_posts_treats_naive_datetime_as_utc(self):
        session = FakeSession()
        api = ThreadsAPI("token", "123", session=session)

        api.list_own_posts(
            since=datetime(2026, 1, 15, 12, 0),
            until=datetime(2026, 1, 16, 12, 0),
        )

        params = session.calls[-1]["params"]
        self.assertEqual(
            params["since"],
            int(datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc).timestamp()),
        )
        self.assertEqual(
            params["until"],
            int(datetime(2026, 1, 16, 12, 0, tzinfo=timezone.utc).timestamp()),
        )

    def test_keyword_search_converts_aware_datetime_to_utc(self):
        session = FakeSession()
        api = ThreadsAPI("token", "123", session=session)
        aware = datetime(2026, 1, 15, 15, 0, tzinfo=timezone(timedelta(hours=3)))

        api.keyword_search("вязание", since=aware)

        params = session.calls[-1]["params"]
        self.assertEqual(
            params["since"],
            int(datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc).timestamp()),
        )


if __name__ == "__main__":
    unittest.main()
