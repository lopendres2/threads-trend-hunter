"""Local tests for Threads API retry/backoff, error unification and rate limits.

No test performs a real HTTP request: every session is a scripted fake and the
sleep function is replaced by a recorder.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from sqlalchemy import select

from threads_trend_hunter.context import create_context
from threads_trend_hunter.integrations.demo import DEMO_PROFILE
from threads_trend_hunter.integrations.threads_api import (
    PublishResult,
    RateLimitInfo,
    ThreadsAPI,
    ThreadsAPIError,
    ThreadsAPIUncertainError,
    describe_api_error,
    parse_retry_after,
)
from threads_trend_hunter.models import (
    Account,
    GeneratedPost,
    OwnPost,
    Publication,
    SyncRun,
)
from threads_trend_hunter.services.rate_limits import (
    RATE_LIMIT_SNAPSHOT_KEY,
    RATE_LIMIT_UNTIL_KEY,
    note_rate_limit,
    rate_limit_remaining,
)
from threads_trend_hunter.services.trends import CollectResult
from threads_trend_hunter.utils import utcnow

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

TOKEN = "FAKE_ACCESS_TOKEN_RESILIENCE"


# --------------------------------------------------------------------------- #
# Fakes and builders
# --------------------------------------------------------------------------- #
class FakeResponse:
    def __init__(self, status_code: int = 200, payload=None, headers=None) -> None:
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.headers = headers or {}

    def json(self):
        return self._payload


class SequenceSession:
    """Return scripted responses/exceptions and record every request."""

    def __init__(self, *results) -> None:
        self.results = list(results)
        self.calls: list[dict] = []

    def request(self, method, url, params=None, data=None, timeout=None, **kwargs):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "params": dict(params or {}),
                "data": dict(data or {}),
                "headers": dict(kwargs.get("headers") or {}),
            }
        )
        if not self.results:
            raise AssertionError("unexpected extra request")
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


def _rate_limit_error(message: str = "Rate limit reached") -> dict:
    return {"error": {"message": message, "code": 4}}


def _http_error(message: str, status_code: int) -> ThreadsAPIError:
    return ThreadsAPIError(message, status_code=status_code)


class _ApiFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.sleeps: list[float] = []

    def _api(self, session, **kwargs) -> ThreadsAPI:
        kwargs.setdefault("max_retries", 3)
        kwargs.setdefault("retry_base_delay", 0.1)
        kwargs.setdefault("retry_max_delay", 1.0)
        return ThreadsAPI(
            TOKEN,
            "1",
            session=session,
            sleep=self.sleeps.append,
            **kwargs,
        )


# --------------------------------------------------------------------------- #
# API-2: retry/backoff for idempotent requests
# --------------------------------------------------------------------------- #
class GetRetryTests(_ApiFixture):
    def test_get_sends_access_token_in_authorization_header_not_url(self):
        session = SequenceSession(FakeResponse(200, {"data": []}))

        self._api(session).get_me()

        call = session.calls[0]
        self.assertNotIn(TOKEN, call["url"])
        self.assertNotIn("access_token", call["params"])
        self.assertNotIn(TOKEN, str(call["params"]))
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {TOKEN}")

    def test_get_retries_after_429_and_honours_zero_retry_after(self):
        session = SequenceSession(
            FakeResponse(429, _rate_limit_error(), {"Retry-After": "0"}),
            FakeResponse(200, {"data": [{"id": "1"}]}),
        )

        result = self._api(session).keyword_search("тест")

        self.assertEqual(result, {"data": [{"id": "1"}]})
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(session.calls[0]["method"], "GET")
        self.assertEqual(self.sleeps, [0.0])

    def test_get_retries_after_503_with_exponential_backoff(self):
        session = SequenceSession(
            FakeResponse(503, {"error": {"message": "unavailable"}}),
            FakeResponse(200, {"data": []}),
        )

        self._api(session).get_me()

        self.assertEqual(len(session.calls), 2)
        self.assertEqual(self.sleeps, [0.1])

    def test_get_honours_numeric_retry_after(self):
        session = SequenceSession(
            FakeResponse(429, _rate_limit_error(), {"Retry-After": "2"}),
            FakeResponse(200, {"data": []}),
        )

        self._api(session, retry_max_delay=10.0).keyword_search("тест")

        self.assertEqual(self.sleeps, [2.0])
        self.assertEqual(len(session.calls), 2)

    def test_retry_after_larger_than_cap_is_not_waited_inside_the_call(self):
        session = SequenceSession(
            FakeResponse(429, _rate_limit_error(), {"Retry-After": "30"})
        )

        with self.assertRaises(ThreadsAPIError) as caught:
            self._api(session, retry_max_delay=1.0).keyword_search("тест")

        self.assertEqual(len(session.calls), 1)
        self.assertEqual(self.sleeps, [])
        self.assertEqual(caught.exception.retry_after, 30.0)
        self.assertTrue(caught.exception.is_rate_limited)

    def test_no_retry_after_403(self):
        session = SequenceSession(
            FakeResponse(403, {"error": {"message": "Forbidden", "code": 10}})
        )

        with self.assertRaises(ThreadsAPIError) as caught:
            self._api(session).get_me()

        self.assertEqual(len(session.calls), 1)
        self.assertEqual(self.sleeps, [])
        self.assertEqual(caught.exception.status_code, 403)
        self.assertTrue(caught.exception.is_permission_error)

    def test_no_retry_after_401_and_token_hint(self):
        session = SequenceSession(
            FakeResponse(
                401,
                {"error": {"message": "Invalid OAuth access token.", "code": 190}},
            )
        )

        with self.assertRaises(ThreadsAPIError) as caught:
            self._api(session).get_me()

        self.assertEqual(len(session.calls), 1)
        self.assertEqual(self.sleeps, [])
        self.assertTrue(caught.exception.is_token_error)
        self.assertIn("Токен истёк", caught.exception.permission_hint)

    def test_number_of_attempts_is_bounded(self):
        session = SequenceSession(
            FakeResponse(503, {"error": {"message": "unavailable"}}),
            FakeResponse(503, {"error": {"message": "unavailable"}}),
            FakeResponse(503, {"error": {"message": "unavailable"}}),
        )

        with self.assertRaises(ThreadsAPIError) as caught:
            self._api(session, max_retries=2).get_me()

        self.assertEqual(len(session.calls), 3)
        self.assertEqual(self.sleeps, [0.1, 0.2])
        self.assertEqual(caught.exception.attempts, 3)

    def test_missing_rate_limit_headers_do_not_break_retries(self):
        session = SequenceSession(
            FakeResponse(429, _rate_limit_error()),
            FakeResponse(200, {"data": []}),
        )

        self._api(session).keyword_search("тест")

        self.assertEqual(len(session.calls), 2)
        self.assertEqual(self.sleeps, [0.1])


class WorkerMessageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:  # pragma: no cover
            raise unittest.SkipTest("PySide6 is not installed")
        cls.app = QApplication.instance() or QApplication([])

    def test_worker_shows_actionable_message_without_traceback(self):
        from threads_trend_hunter.ui.widgets import Worker

        def fail():
            raise ThreadsAPIError(
                f"Too many requests /me?access_token={TOKEN}",
                status_code=429,
                error_code=4,
                retry_after=5,
            )

        messages: list[str] = []
        worker = Worker(fail)
        worker.signals.error.connect(messages.append)
        worker.run()

        self.assertEqual(len(messages), 1)
        self.assertIn("лимит Threads API", messages[0])
        self.assertNotIn("Traceback", messages[0])
        self.assertNotIn(TOKEN, messages[0])

    def test_worker_shows_uncertain_publish_instruction(self):
        from threads_trend_hunter.ui.widgets import Worker

        def fail():
            raise ThreadsAPIUncertainError("Connection dropped", network_error=True)

        messages: list[str] = []
        worker = Worker(fail)
        worker.signals.error.connect(messages.append)
        worker.run()

        self.assertEqual(len(messages), 1)
        self.assertIn("Проверьте публикацию", messages[0])
        self.assertNotIn("Traceback", messages[0])

    def test_worker_redacts_secret_from_plain_exception_and_log(self):
        from threads_trend_hunter.ui.widgets import Worker

        def fail():
            raise ValueError(f"Ошибка с токеном {TOKEN}")

        messages: list[str] = []
        worker = Worker(fail, secret_values=(TOKEN,))
        worker.signals.error.connect(messages.append)
        with self.assertLogs("threads_trend_hunter.ui.worker", level="ERROR") as logs:
            worker.run()

        output = "\n".join(logs.output)
        self.assertEqual(len(messages), 1)
        self.assertNotIn(TOKEN, messages[0])
        self.assertNotIn(TOKEN, output)
        self.assertNotIn("Traceback", messages[0])
        self.assertNotIn("Traceback", output)
        self.assertIn("ValueError", output)
        self.assertIn("Ошибка с токеном", messages[0])

    def test_base_page_passes_current_secrets_to_worker(self):
        from threads_trend_hunter.ui.widgets import AppSignals, BasePage

        class _Store:
            def __init__(self) -> None:
                self.values = {
                    "threads_access_token": TOKEN,
                    "openai_api_key": "FAKE_OPENAI_KEY",
                }

            def get(self, name: str) -> str | None:
                return self.values.get(name)

        page = BasePage(SimpleNamespace(secrets=_Store()), AppSignals())
        try:
            expected = page._secret_values()
            self.assertIn(TOKEN, expected)
            self.assertIn("FAKE_OPENAI_KEY", expected)

            with patch("threads_trend_hunter.ui.widgets.Worker") as worker_cls:
                with patch(
                    "threads_trend_hunter.ui.widgets.QThreadPool.globalInstance"
                ):
                    page.run_task(lambda: None)

            self.assertEqual(
                worker_cls.call_args.kwargs["secret_values"], expected
            )
        finally:
            page.deleteLater()


class RetryAfterParsingTests(unittest.TestCase):
    def test_invalid_value_is_ignored(self):
        self.assertIsNone(parse_retry_after("not-a-number"))

    def test_negative_seconds_are_clamped(self):
        self.assertEqual(parse_retry_after("-5"), 0.0)

    def test_http_date_is_supported(self):
        moment = datetime.now(timezone.utc) + timedelta(seconds=20)
        parsed = parse_retry_after(format_datetime(moment))

        self.assertIsNotNone(parsed)
        self.assertGreater(parsed, 10)
        self.assertLess(parsed, 30)

    def test_empty_value_is_ignored(self):
        self.assertIsNone(parse_retry_after(""))
        self.assertIsNone(parse_retry_after(None))


# --------------------------------------------------------------------------- #
# API-2: side-effecting POST policy
# --------------------------------------------------------------------------- #
class PublishPostTests(_ApiFixture):
    def test_publish_is_not_retried_after_read_timeout(self):
        session = SequenceSession(
            requests.ReadTimeout(f"read timeout /threads_publish?access_token={TOKEN}")
        )

        with self.assertRaises(ThreadsAPIUncertainError) as caught:
            self._api(session).publish_container("container-1")

        self.assertEqual(len(session.calls), 1)
        self.assertEqual(self.sleeps, [])
        self.assertTrue(caught.exception.uncertain)
        self.assertIn("Проверьте публикацию", describe_api_error(caught.exception))

    def test_publish_is_not_retried_after_ambiguous_connection_error(self):
        session = SequenceSession(
            requests.ConnectionError(
                f"connection reset /threads_publish?access_token={TOKEN}"
            )
        )

        with self.assertRaises(ThreadsAPIUncertainError) as caught:
            self._api(session).publish_container("container-1")

        self.assertEqual(len(session.calls), 1)
        self.assertEqual(self.sleeps, [])
        self.assertTrue(caught.exception.uncertain)

    def test_publish_is_not_retried_after_5xx(self):
        session = SequenceSession(
            FakeResponse(503, {"error": {"message": "unavailable"}})
        )

        with self.assertRaises(ThreadsAPIUncertainError):
            self._api(session).publish_container("container-1")

        self.assertEqual(len(session.calls), 1)
        self.assertEqual(self.sleeps, [])

    def test_safe_temporary_post_retries_only_on_429(self):
        session = SequenceSession(
            FakeResponse(429, _rate_limit_error(), {"Retry-After": "1"}),
            FakeResponse(200, {"id": "container-ok"}),
        )

        container_id = self._api(session).create_text_container("Привет")

        self.assertEqual(container_id, "container-ok")
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(self.sleeps, [1.0])

    def test_container_creation_does_not_retry_after_5xx(self):
        session = SequenceSession(
            FakeResponse(500, {"error": {"message": "server error"}})
        )

        with self.assertRaises(ThreadsAPIUncertainError):
            self._api(session).create_text_container("Привет")

        self.assertEqual(len(session.calls), 1)
        self.assertEqual(self.sleeps, [])

    def test_generic_transport_error_on_post_is_uncertain(self):
        session = SequenceSession(
            requests.HTTPError(f"protocol error /threads_publish?access_token={TOKEN}")
        )

        with self.assertRaises(ThreadsAPIUncertainError) as caught:
            self._api(session).publish_container("container-1")

        self.assertTrue(caught.exception.uncertain)
        self.assertNotIn(TOKEN, str(caught.exception))
        self.assertEqual(len(session.calls), 1)

    def test_missing_publish_id_is_uncertain(self):
        session = SequenceSession(FakeResponse(200, {"id": ""}))

        with self.assertRaises(ThreadsAPIUncertainError) as caught:
            self._api(session).publish_container("container-1")

        self.assertTrue(caught.exception.uncertain)
        self.assertIn("id", str(caught.exception))

    def test_missing_container_id_is_uncertain(self):
        session = SequenceSession(FakeResponse(200, {}))

        with self.assertRaises(ThreadsAPIUncertainError) as caught:
            self._api(session).create_text_container("Привет")

        self.assertTrue(caught.exception.uncertain)

    def test_wait_for_container_timeout_raises_instead_of_returning_in_progress(self):
        api = self._api(SequenceSession())
        with patch.object(api, "_get", return_value={"status": "IN_PROGRESS"}):
            with self.assertRaises(ThreadsAPIError) as caught:
                api.wait_for_container("container-1", attempts=2, delay=0)

        self.assertFalse(caught.exception.uncertain)
        self.assertIn("IN_PROGRESS", str(caught.exception))

    def test_publish_text_does_not_publish_unconfirmed_container(self):
        api = self._api(SequenceSession())
        with patch.object(api, "create_text_container", return_value="container-1"), patch.object(
            api, "wait_for_container", return_value="IN_PROGRESS"
        ), patch.object(api, "publish_container") as publish:
            with self.assertRaises(ThreadsAPIError):
                api.publish_text("Привет", wait_attempts=1)

        publish.assert_not_called()


# --------------------------------------------------------------------------- #
# API-3/API-4: unified messages, hints and documented headers
# --------------------------------------------------------------------------- #
class ErrorMessageTests(_ApiFixture):
    def test_429_message_includes_wait_time(self):
        exc = ThreadsAPIError(
            "Rate limit reached",
            status_code=429,
            error_code=4,
            retry_after=7,
        )

        message = describe_api_error(exc)

        self.assertIn("лимит Threads API", message)
        self.assertIn("7", message)

    def test_5xx_message_mentions_temporary_unavailability(self):
        exc = ThreadsAPIError("Server error", status_code=503)

        self.assertIn("временно недоступен", describe_api_error(exc))

    def test_permission_hint_names_required_scopes(self):
        exc = ThreadsAPIError("Forbidden", status_code=403, error_code=10)

        hint = exc.permission_hint

        self.assertIn("threads_content_publish", hint)
        self.assertIn("threads_keyword_search", hint)

    def test_uncertain_message_requires_manual_check(self):
        exc = ThreadsAPIUncertainError("Network result unknown", network_error=True)

        message = describe_api_error(exc)

        self.assertIn("Результат запроса неизвестен", message)
        self.assertIn("Проверьте публикацию", message)

    def test_documented_rate_limit_headers_are_captured(self):
        usage = {"call_count": 90, "total_cputime": 20, "total_time": 30}
        business = {"123": [{"call_count": 40, "total_cputime": 10, "total_time": 5}]}
        session = SequenceSession(
            FakeResponse(
                429,
                _rate_limit_error(),
                {
                    "Retry-After": "3",
                    "X-App-Usage": json.dumps(usage),
                    "X-Business-Use-Case-Usage": json.dumps(business),
                },
            )
        )

        with self.assertRaises(ThreadsAPIError) as caught:
            self._api(session, max_retries=0).get_me()

        info = caught.exception.rate_limit
        self.assertEqual(info.retry_after, 3.0)
        self.assertEqual(info.app_usage, usage)
        self.assertEqual(info.business_use_case_usage, business)
        self.assertEqual(info.usage_percent, 90.0)

    def test_missing_rate_limit_headers_are_tolerated(self):
        session = SequenceSession(FakeResponse(429, _rate_limit_error()))

        with self.assertRaises(ThreadsAPIError) as caught:
            self._api(session, max_retries=0).get_me()

        info = caught.exception.rate_limit
        self.assertIsNone(info.retry_after)
        self.assertIsNone(info.app_usage)
        self.assertIsNone(info.business_use_case_usage)
        self.assertIsNone(info.usage_percent)

    def test_retry_never_leaks_access_token_in_message_or_payload(self):
        payload = {
            "error": {
                "message": f"Rate limited for /me?access_token={TOKEN}",
                "code": 4,
            }
        }
        session = SequenceSession(
            FakeResponse(429, payload),
            FakeResponse(429, payload),
            FakeResponse(429, payload),
        )

        with self.assertLogs("threads_trend_hunter", level="WARNING") as captured:
            with self.assertRaises(ThreadsAPIError) as caught:
                self._api(session, max_retries=2).get_me()

        self.assertNotIn(TOKEN, str(caught.exception))
        self.assertNotIn(TOKEN, str(caught.exception.payload))
        self.assertNotIn(TOKEN, "\n".join(captured.output))


# --------------------------------------------------------------------------- #
# Services: unified UI-facing messages and rate-limit hand-off
# --------------------------------------------------------------------------- #
class _ServiceFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.context = create_context(Path(self.tmp.name), test_mode=True)
        self.context.bootstrap_demo()
        self.context.settings.set("demo_mode", False)
        self.context.secrets._memory["threads_access_token"] = TOKEN
        with self.context.db.session() as session:
            account = Account(
                threads_user_id="acc-resilience",
                username="resilience",
                name="resilience",
                is_active=True,
            )
            session.add(account)
            session.flush()
            self.account_id = account.id
        self.context.settings.set_many(
            {
                "threads_user_id": "acc-resilience",
                "threads_username": "resilience",
            }
        )

    def tearDown(self) -> None:
        self.context.shutdown()
        self.tmp.cleanup()

    def _new_post(self):
        trend = self.context.trends.top_trends(1)[0]
        return self.context.generation.generate(trend.id, count=1)[0]

    def _schedule(self, *, manual: bool = True) -> Publication:
        post = self._new_post()
        return self.context.publishing.schedule(
            post.id,
            utcnow() + timedelta(hours=1),
            requires_manual_approval=manual,
        )


class _PublishAPI:
    def __init__(self, exc: BaseException | None = None) -> None:
        self.exc = exc
        self.calls = 0

    def publish_text(self, text: str):
        self.calls += 1
        if self.exc is not None:
            raise self.exc
        return PublishResult(media_id="external-resilience", permalink="")


class PublishingMessageTests(_ServiceFixture):
    def test_permission_hint_is_stored_for_token_error(self):
        publication = self._schedule()
        fake = _PublishAPI(
            ThreadsAPIError(
                "Invalid OAuth access token.",
                status_code=401,
                error_code=190,
            )
        )

        with patch.object(self.context.accounts, "api", return_value=fake):
            with self.assertRaises(ThreadsAPIError):
                self.context.publishing.publish_publication(publication.id)

        saved = self.context.publishing.get(publication.id)
        self.assertEqual(saved.status, "failed")
        self.assertIn("Токен истёк", saved.last_error)
        self.assertEqual(fake.calls, 1)

    def test_uncertain_result_is_explained_and_not_repeated(self):
        publication = self._schedule()
        fake = _PublishAPI(
            ThreadsAPIUncertainError("Connection dropped", network_error=True)
        )

        with patch.object(self.context.accounts, "api", return_value=fake):
            with self.assertRaises(ThreadsAPIUncertainError):
                self.context.publishing.publish_publication(publication.id)

        saved = self.context.publishing.get(publication.id)
        self.assertEqual(saved.status, "uncertain")
        self.assertIn("Результат запроса неизвестен", saved.last_error)
        self.assertIn("Проверьте публикацию", saved.last_error)
        self.assertIn("Автоматический повтор заблокирован", saved.last_error)
        self.assertEqual(fake.calls, 1)

        # process_due only picks `scheduled` rows, so an uncertain
        # publication can never be re-sent automatically.
        self.context.publishing.process_due(now=utcnow() + timedelta(days=1))
        self.assertEqual(fake.calls, 1)


class PublishingUncertainTests(_ServiceFixture):
    def _post_status(self, publication: Publication) -> str | None:
        with self.context.db.session() as session:
            post = session.get(GeneratedPost, publication.generated_post_id)
            return post.status if post is not None else None

    def _own_posts(self, external_id: str) -> list[OwnPost]:
        with self.context.db.session() as session:
            return list(
                session.scalars(
                    select(OwnPost).where(OwnPost.external_id == external_id)
                ).all()
            )

    def test_uncertain_post_requires_manual_check_and_cannot_be_rescheduled(self):
        publication = self._schedule()
        fake = _PublishAPI(
            ThreadsAPIUncertainError("Connection dropped", network_error=True)
        )

        with patch.object(self.context.accounts, "api", return_value=fake):
            with self.assertRaises(ThreadsAPIUncertainError):
                self.context.publishing.publish_publication(publication.id)

        saved = self.context.publishing.get(publication.id)
        self.assertEqual(saved.status, "uncertain")
        self.assertEqual(self._post_status(saved), "uncertain")
        self.assertIn("Автоматический повтор заблокирован", saved.last_error)
        self.assertEqual(fake.calls, 1)

        self.context.publishing.process_due(now=utcnow() + timedelta(days=1))
        self.assertEqual(fake.calls, 1)

        with self.assertRaises(ValueError):
            self.context.publishing.reschedule(
                publication.id, utcnow() + timedelta(hours=2)
            )
        with self.assertRaises(ValueError):
            self.context.publishing.publish_publication(publication.id)
        with self.assertRaises(ValueError):
            self.context.publishing.approve(publication.id)

    def test_successful_post_with_local_save_error_is_uncertain(self):
        publication = self._schedule()
        fake = _PublishAPI()

        with patch.object(self.context.accounts, "api", return_value=fake):
            with patch.object(
                self.context.publishing,
                "_mark_published",
                side_effect=RuntimeError("disk full"),
            ):
                with self.assertRaises(ThreadsAPIUncertainError):
                    self.context.publishing.publish_publication(publication.id)

        saved = self.context.publishing.get(publication.id)
        self.assertEqual(saved.status, "uncertain")
        self.assertEqual(self._post_status(saved), "uncertain")
        self.assertIn("локальное сохранение", saved.last_error)
        self.assertEqual(fake.calls, 1)
        self.assertEqual(self._own_posts("external-resilience"), [])

        with self.assertRaises(ValueError):
            self.context.publishing.reschedule(
                publication.id, utcnow() + timedelta(hours=2)
            )

    def test_pre_send_error_stays_failed_and_can_be_rescheduled(self):
        publication = self._schedule()
        with self.context.db.session() as session:
            stored = session.get(Publication, publication.id)
            stored.source = "demo"

        fake = _PublishAPI()
        with patch.object(self.context.accounts, "api", return_value=fake):
            with self.assertRaises(ThreadsAPIError):
                self.context.publishing.publish_publication(publication.id)

        saved = self.context.publishing.get(publication.id)
        self.assertEqual(saved.status, "failed")
        self.assertEqual(self._post_status(saved), "failed")
        self.assertEqual(fake.calls, 0)

        rescheduled = self.context.publishing.reschedule(
            publication.id, utcnow() + timedelta(hours=2)
        )
        self.assertEqual(rescheduled.status, "scheduled")
        self.assertEqual(self._post_status(rescheduled), "scheduled")

    def test_normal_publication_succeeds(self):
        publication = self._schedule()
        fake = _PublishAPI()

        with patch.object(self.context.accounts, "api", return_value=fake):
            published = self.context.publishing.publish_publication(publication.id)

        self.assertEqual(published.status, "published")
        self.assertEqual(self._post_status(published), "published")
        self.assertEqual(fake.calls, 1)
        own_posts = self._own_posts("external-resilience")
        self.assertEqual(len(own_posts), 1)
        self.assertEqual(own_posts[0].account_id, self.account_id)


class RateLimitHandOffTests(_ServiceFixture):
    def test_note_rate_limit_persists_window_and_headers(self):
        exc = ThreadsAPIError(
            "Rate limit reached",
            status_code=429,
            error_code=4,
            retry_after=30,
            rate_limit=RateLimitInfo(
                retry_after=30, app_usage={"call_count": 100}
            ),
        )

        note_rate_limit(self.context.settings, exc)

        remaining = rate_limit_remaining(self.context.settings)
        self.assertGreater(remaining, 20)
        self.assertLessEqual(remaining, 31)
        snapshot = json.loads(
            self.context.settings.get(RATE_LIMIT_SNAPSHOT_KEY)
        )
        self.assertEqual(snapshot["status_code"], 429)
        self.assertEqual(snapshot["app_usage"], {"call_count": 100})

    def test_manual_publish_is_blocked_without_marking_failure(self):
        publication = self._schedule()
        fake = _PublishAPI()
        self.context.settings.set(
            RATE_LIMIT_UNTIL_KEY,
            (utcnow() + timedelta(seconds=60)).isoformat(),
        )

        with patch.object(self.context.accounts, "api", return_value=fake):
            with self.assertRaises(ThreadsAPIError) as caught:
                self.context.publishing.publish_publication(publication.id)

        self.assertEqual(fake.calls, 0)
        self.assertIn("паузе", str(caught.exception))
        saved = self.context.publishing.get(publication.id)
        self.assertEqual(saved.status, "scheduled")
        self.assertEqual(saved.attempts, 0)

    def test_429_from_publish_text_keeps_publication_scheduled(self):
        publication = self._schedule()
        fake = _PublishAPI(
            ThreadsAPIError(
                "Rate limit reached",
                status_code=429,
                error_code=4,
                retry_after=60,
            )
        )

        with patch.object(self.context.accounts, "api", return_value=fake):
            with self.assertRaises(ThreadsAPIError) as caught:
                self.context.publishing.publish_publication(publication.id)

        self.assertTrue(caught.exception.is_rate_limited)
        self.assertEqual(fake.calls, 1)
        saved = self.context.publishing.get(publication.id)
        self.assertEqual(saved.status, "scheduled")
        self.assertEqual(saved.attempts, 0)
        self.assertIn("Rate limit reached", saved.last_error)
        self.assertGreater(rate_limit_remaining(self.context.settings), 0)
        with self.context.db.session() as session:
            post = session.get(GeneratedPost, saved.generated_post_id)
            self.assertEqual(post.status, "scheduled")
            own_posts = session.scalars(
                select(OwnPost).where(OwnPost.account_id == saved.account_id)
            ).all()
            self.assertEqual(own_posts, [])

        # Once the pause is over the same publication can be sent normally.
        self.context.settings.set(RATE_LIMIT_UNTIL_KEY, "")
        fake.exc = None
        with patch.object(self.context.accounts, "api", return_value=fake):
            resumed = self.context.publishing.publish_publication(publication.id)

        self.assertEqual(resumed.status, "published")
        self.assertEqual(fake.calls, 2)

    def test_process_due_stops_after_first_429_without_failing_queue(self):
        self.context.settings.set_many(
            {
                "require_manual_approval": False,
                "auto_publish_enabled": True,
            }
        )
        first = self._schedule(manual=False)
        second = self._schedule(manual=False)
        fake = _PublishAPI(
            ThreadsAPIError(
                "Rate limit reached",
                status_code=429,
                error_code=4,
                retry_after=60,
            )
        )
        now = utcnow() + timedelta(hours=2)

        with patch.object(self.context.accounts, "api", return_value=fake):
            result = self.context.publishing.process_due(now=now)

        self.assertEqual(result["published"], 0)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(fake.calls, 1)
        self.assertGreater(rate_limit_remaining(self.context.settings), 0)
        for publication in (first, second):
            saved = self.context.publishing.get(publication.id)
            self.assertEqual(saved.status, "scheduled")
            with self.context.db.session() as session:
                post = session.get(GeneratedPost, saved.generated_post_id)
                self.assertEqual(post.status, "scheduled")
        with self.context.db.session() as session:
            own_posts = session.scalars(
                select(OwnPost).where(OwnPost.account_id == first.account_id)
            ).all()
            self.assertEqual(own_posts, [])

        # The queue was not lost: after the pause both publications go out.
        self.context.settings.set(RATE_LIMIT_UNTIL_KEY, "")
        fake.exc = None
        with patch.object(self.context.accounts, "api", return_value=fake):
            resumed = self.context.publishing.process_due(now=now)

        self.assertEqual(resumed["published"], 2)
        self.assertEqual(resumed["failed"], 0)
        self.assertEqual(fake.calls, 3)
        for publication in (first, second):
            self.assertEqual(
                self.context.publishing.get(publication.id).status, "published"
            )

    def test_process_due_skips_real_api_while_paused_then_resumes(self):
        self.context.settings.set_many(
            {
                "require_manual_approval": False,
                "auto_publish_enabled": True,
            }
        )
        publication = self._schedule(manual=False)
        fake = _PublishAPI()
        future = utcnow() + timedelta(hours=2)
        self.context.settings.set(
            RATE_LIMIT_UNTIL_KEY, future.isoformat()
        )

        with patch.object(self.context.accounts, "api", return_value=fake):
            paused = self.context.publishing.process_due(now=future)
            self.assertEqual(paused["published"], 0)
            self.assertEqual(fake.calls, 0)

            self.context.settings.set(RATE_LIMIT_UNTIL_KEY, "")
            resumed = self.context.publishing.process_due(now=future)

        self.assertEqual(resumed["published"], 1)
        self.assertEqual(fake.calls, 1)
        self.assertEqual(
            self.context.publishing.get(publication.id).status, "published"
        )

    def test_scheduler_skips_collection_until_window_expires(self):
        self.context.settings.set(
            RATE_LIMIT_UNTIL_KEY,
            (utcnow() + timedelta(seconds=60)).isoformat(),
        )
        fake_collect = Mock(
            return_value=SimpleNamespace(fetched=1, inserted=0)
        )

        with patch.object(self.context.trends, "collect", fake_collect):
            self.context.scheduler._collect_trends()
        fake_collect.assert_not_called()

        self.context.settings.set(RATE_LIMIT_UNTIL_KEY, "")
        with patch.object(self.context.trends, "collect", fake_collect):
            self.context.scheduler._collect_trends()
        fake_collect.assert_called_once_with()

    def test_scheduler_skips_account_sync_until_window_expires(self):
        self.context.settings.set(
            RATE_LIMIT_UNTIL_KEY,
            (utcnow() + timedelta(seconds=60)).isoformat(),
        )

        with patch.object(self.context.accounts, "sync_profile") as profile, patch.object(
            self.context.accounts, "sync_own_posts"
        ) as posts:
            self.context.scheduler._sync_account()

        profile.assert_not_called()
        posts.assert_not_called()


class CollectionPermissionHintTests(_ServiceFixture):
    def test_trend_collection_error_contains_permission_hint(self):
        class _SearchAPI:
            def search_posts(self, *_args, **_kwargs):
                raise ThreadsAPIError(
                    "Missing permission", status_code=403, error_code=10
                )

        with patch.object(
            self.context.accounts, "api", return_value=_SearchAPI()
        ):
            result = self.context.trends.collect(keywords=["тест"])

        self.assertEqual(len(result.errors), 1)
        self.assertIn("threads_content_publish", result.errors[0])
        self.assertIn("threads_keyword_search", result.errors[0])

    def test_sync_run_message_contains_permission_hint(self):
        class _SyncAPI:
            def get_own_posts(self, **_kwargs):
                raise ThreadsAPIError(
                    "Missing permission", status_code=403, error_code=10
                )

        with patch.object(
            self.context.accounts, "api", return_value=_SyncAPI()
        ):
            with self.assertRaises(ThreadsAPIError):
                self.context.accounts.sync_own_posts(limit=5)

        with self.context.db.session() as session:
            run = session.scalars(
                select(SyncRun)
                .where(SyncRun.run_type == "own_posts")
                .order_by(SyncRun.id.desc())
            ).first()

        self.assertIsNotNone(run)
        self.assertEqual(run.status, "error")
        self.assertIn("threads_content_publish", run.message)


class CollectionOutcomeTests(_ServiceFixture):
    @staticmethod
    def _item(index: int) -> dict:
        return {
            "id": f"outcome-{index}",
            "text": f"Trend {index}",
            "username": "author",
            "timestamp": utcnow().isoformat(),
        }

    def _collect(self, responses, *, keywords=("one",)):
        class _SearchAPI:
            def __init__(self):
                self.responses = list(responses)
                self.calls: list[str] = []

            def search_posts(self, query, **_kwargs):
                self.calls.append(query)
                response = self.responses.pop(0)
                if isinstance(response, BaseException):
                    raise response
                return response

        fake = _SearchAPI()
        with patch.object(self.context.accounts, "api", return_value=fake):
            result = self.context.trends.collect(keywords=list(keywords))
        return result, fake

    def test_collection_full_success(self):
        from threads_trend_hunter.ui.pages.settings import collection_notice

        result, fake = self._collect([[self._item(1)]])

        self.assertEqual(result.outcome, "success")
        self.assertEqual(result.errors, [])
        self.assertEqual(result.fetched, 1)
        self.assertEqual(fake.calls, ["one"])
        tone, message = collection_notice(result, TOKEN)
        self.assertEqual(tone, "success")
        self.assertIn("Найдено 1", message)

    def test_collection_partial_success_is_not_reported_as_full_success(self):
        from threads_trend_hunter.ui.pages.settings import collection_notice

        error = ThreadsAPIError(
            "Missing permission", status_code=403, error_code=10
        )
        result, fake = self._collect(
            [[self._item(1)], error], keywords=("one", "two")
        )

        self.assertEqual(result.outcome, "partial")
        self.assertEqual(result.fetched, 1)
        self.assertEqual(len(result.errors), 1)
        self.assertIn("threads_content_publish", result.errors[0])
        self.assertEqual(fake.calls, ["one", "two"])
        tone, message = collection_notice(result, TOKEN)
        self.assertEqual(tone, "warning")
        self.assertIn("Найдено 1", message)
        self.assertIn("Часть запросов не удалась", message)
        self.assertIn("threads_content_publish", message)

    def test_collection_full_401_is_failure_without_token_leak(self):
        from threads_trend_hunter.ui.pages.settings import collection_notice

        error = ThreadsAPIError(
            f"Token {TOKEN} rejected",
            status_code=401,
            error_code=190,
            secrets=(TOKEN,),
        )
        result, _fake = self._collect([error])

        self.assertEqual(result.outcome, "failed")
        self.assertEqual(result.fetched, 0)
        self.assertEqual(len(result.errors), 1)
        self.assertNotIn(TOKEN, result.errors[0])
        tone, message = collection_notice(result, TOKEN)
        self.assertEqual(tone, "danger")
        self.assertIn("Сбор трендов не удался", message)
        self.assertNotIn(TOKEN, message)

    def test_collection_full_429_is_failure_and_stops_keywords(self):
        from threads_trend_hunter.ui.pages.settings import collection_notice

        error = ThreadsAPIError(
            "Rate limit reached",
            status_code=429,
            error_code=4,
            retry_after=60,
            secrets=(TOKEN,),
        )
        result, fake = self._collect([error], keywords=("one", "two"))

        self.assertEqual(result.outcome, "failed")
        self.assertEqual(result.fetched, 0)
        self.assertEqual(len(result.errors), 1)
        self.assertEqual(fake.calls, ["one"])
        self.assertGreater(rate_limit_remaining(self.context.settings), 0)
        tone, message = collection_notice(result, TOKEN)
        self.assertEqual(tone, "danger")
        self.assertIn("Сбор трендов не удался", message)
        self.assertNotIn(TOKEN, message)

    def test_scheduler_logs_partial_collection_safely(self):
        result = CollectResult(
            fetched=1,
            inserted=0,
            updated=0,
            scored=0,
            message="partial",
            errors=[f"token {TOKEN} rejected"],
        )
        with patch.object(self.context.trends, "collect", return_value=result):
            with self.assertLogs(
                "threads_trend_hunter.scheduler", level="WARNING"
            ) as logs:
                self.context.scheduler._collect_trends()

        output = "\n".join(logs.output)
        self.assertIn("частично", output)
        self.assertIn("token", output)
        self.assertNotIn(TOKEN, output)


class AccountSyncFailClosedTests(_ServiceFixture):
    def _active_id(self) -> int | None:
        account = self.context.accounts.active_account()
        return account.id if account is not None else None

    def _own_post_keys(self) -> set[tuple[int, str]]:
        with self.context.db.session() as session:
            return {
                (post.account_id, post.external_id)
                for post in session.scalars(select(OwnPost)).all()
            }

    def _remove_stored_token(self) -> None:
        """Hide the fixture token without touching a real keyring/env token."""
        self.context.secrets._memory.pop("threads_access_token", None)
        self.context.secrets._keyring = None

    def test_real_profile_without_token_fails_closed(self):
        self._remove_stored_token()
        active_before = self._active_id()
        posts_before = self._own_post_keys()

        with patch.dict(os.environ, {"THREADS_ACCESS_TOKEN": ""}, clear=False):
            with self.assertRaises(ThreadsAPIError) as caught:
                self.context.accounts.sync_profile()

            self.assertIn("токен", str(caught.exception).lower())
            self.assertEqual(self._active_id(), active_before)
            self.assertEqual(self._own_post_keys(), posts_before)

            with self.assertRaises(ThreadsAPIError):
                self.context.accounts.sync_own_posts()
        self.assertEqual(self._active_id(), active_before)
        self.assertEqual(self._own_post_keys(), posts_before)

    def test_real_profile_with_expired_token_fails_closed(self):
        with self.context.db.session() as session:
            account = session.get(Account, self.account_id)
            account.token_expires_at = utcnow() - timedelta(hours=1)
        active_before = self._active_id()
        posts_before = self._own_post_keys()

        with self.assertRaises(ThreadsAPIError) as caught:
            self.context.accounts.sync_profile()

        self.assertIn("истёк", str(caught.exception).lower())
        self.assertEqual(self._active_id(), active_before)
        self.assertEqual(self._own_post_keys(), posts_before)

        with self.assertRaises(ThreadsAPIError):
            self.context.accounts.sync_own_posts()
        self.assertEqual(self._active_id(), active_before)
        self.assertEqual(self._own_post_keys(), posts_before)

    def test_real_api_error_does_not_return_demo_data(self):
        error = ThreadsAPIError(
            "Token rejected", status_code=401, error_code=190
        )

        class _FailingAPI:
            def get_me(self):
                raise error

            def get_own_posts(self, **_kwargs):
                raise error

        active_before = self._active_id()
        posts_before = self._own_post_keys()
        with patch.object(
            self.context.accounts, "api", return_value=_FailingAPI()
        ):
            with self.assertRaises(ThreadsAPIError):
                self.context.accounts.sync_profile()

            with self.assertRaises(ThreadsAPIError):
                self.context.accounts.sync_own_posts(limit=5)

        self.assertEqual(self._active_id(), active_before)
        self.assertEqual(self._own_post_keys(), posts_before)

    def test_real_sync_success(self):
        class _SuccessAPI:
            def get_me(self):
                return {
                    "id": "acc-resilience",
                    "username": "resilience-new",
                    "name": "Resilience New",
                }

            def user_insights(self, _metrics):
                return {"data": []}

            def get_own_posts(self, *, limit, since):
                return [
                    {
                        "id": "sync-real-1",
                        "text": "Real post",
                        "timestamp": utcnow().isoformat(),
                    }
                ]

            def media_insights(self, _media_id):
                return {"data": []}

        fake = _SuccessAPI()
        with patch.object(self.context.accounts, "api", return_value=fake):
            account = self.context.accounts.sync_profile()
            result = self.context.accounts.sync_own_posts(
                limit=5, with_insights=False
            )

        self.assertEqual(account.threads_user_id, "acc-resilience")
        self.assertEqual(account.username, "resilience-new")
        self.assertEqual(result, {"fetched": 1, "inserted": 1, "updated": 0})
        self.assertIn(
            (self.account_id, "sync-real-1"), self._own_post_keys()
        )

    def test_demo_sync_still_works_without_token(self):
        self._remove_stored_token()
        self.context.settings.set("demo_mode", True)

        with patch.dict(os.environ, {"THREADS_ACCESS_TOKEN": ""}, clear=False):
            account = self.context.accounts.sync_profile()
            result = self.context.accounts.sync_own_posts()

        self.assertEqual(account.threads_user_id, DEMO_PROFILE["id"])
        self.assertGreater(result["fetched"], 0)
        self.assertEqual(result["inserted"], 0)


if __name__ == "__main__":
    unittest.main()
