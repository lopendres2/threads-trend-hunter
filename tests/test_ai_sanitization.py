"""AI-provider errors must never write secrets to logs or user messages."""

from __future__ import annotations

import os
import unittest
from types import SimpleNamespace

from threads_trend_hunter.services.ai import AIService
from threads_trend_hunter.utils import utcnow

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

FAKE_KEY = "sk-FAKE-AI-SECRET-1234567890"
FAKE_THREADS_TOKEN = "FAKE_THREADS_TOKEN_AI_SANITIZATION"


class _Settings:
    def get(self, name, default=None):
        return default


class _Secrets:
    def __init__(self, values=None) -> None:
        self.values = values or {}

    def get(self, name):
        return self.values.get(name)


class _FailingClient:
    def __init__(self, message: str) -> None:
        self.message = message
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._create)
        )

    def _create(self, **_kwargs):
        raise RuntimeError(self.message)


def _service(message: str, *, secrets=None) -> AIService:
    return AIService(
        _Settings(),
        _Secrets(secrets or {"openai_api_key": FAKE_KEY}),
        client_factory=lambda _key, _url: _FailingClient(message),
    )


def _trend() -> SimpleNamespace:
    return SimpleNamespace(
        id=1,
        text="Связала сумку из остатков пряжи и показываю процесс.",
        topic="сумки",
        ai_notes="",
        author_username="author",
        published_at=utcnow(),
        likes=10,
        replies=2,
        reposts=1,
        views=100,
        search_rank=1,
    )


class AIProviderSanitizationTests(unittest.TestCase):
    def test_account_analysis_logs_and_message_are_safe(self):
        service = _service(f"Incorrect API key provided: {FAKE_KEY}")

        with self.assertLogs("threads_trend_hunter.ai", level="WARNING") as logs:
            result = service.analyze_account(
                {
                    "username": "demo",
                    "name": "Demo",
                    "biography": "",
                    "followers_count": 0,
                },
                [],
            )

        output = "\n".join(logs.output)
        error = result.get("_error", "")
        self.assertNotIn(FAKE_KEY, output)
        self.assertNotIn(FAKE_KEY, error)
        self.assertIn("RuntimeError", error)
        self.assertIn("AI-анализ аккаунта", output)

    def test_trend_analysis_logs_are_safe(self):
        service = _service(f"Authorization failed for {FAKE_KEY}")

        with self.assertLogs("threads_trend_hunter.ai", level="WARNING") as logs:
            result = service.analyze_trends([_trend()])

        output = "\n".join(logs.output)
        self.assertEqual(result, {})
        self.assertNotIn(FAKE_KEY, output)
        self.assertIn("RuntimeError", output)
        self.assertIn("AI-анализ трендов", output)

    def test_generation_fallback_logs_are_safe(self):
        service = _service(f"Invalid key: {FAKE_KEY}")

        with self.assertLogs("threads_trend_hunter.ai", level="WARNING") as logs:
            variants = service.generate_variants(_trend(), None, count=2)

        output = "\n".join(logs.output)
        self.assertTrue(variants)
        self.assertNotIn(FAKE_KEY, output)
        self.assertIn("RuntimeError", output)
        self.assertIn("Генерация AI", output)

    def test_safe_error_removes_all_configured_secrets(self):
        service = _service(
            "unused",
            secrets={
                "openai_api_key": FAKE_KEY,
                "threads_access_token": FAKE_THREADS_TOKEN,
            },
        )

        safe = service._safe_error(
            RuntimeError(f"key={FAKE_KEY} token={FAKE_THREADS_TOKEN}")
        )

        self.assertIn("RuntimeError", safe)
        self.assertNotIn(FAKE_KEY, safe)
        self.assertNotIn(FAKE_THREADS_TOKEN, safe)


class AIWorkerSanitizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:  # pragma: no cover
            raise unittest.SkipTest("PySide6 is not installed")
        cls.app = QApplication.instance() or QApplication([])

    def test_worker_redacts_ai_key_from_ui_and_log(self):
        from threads_trend_hunter.ui.widgets import Worker

        def fail():
            raise RuntimeError(f"Incorrect API key provided: {FAKE_KEY}")

        messages: list[str] = []
        worker = Worker(fail, secret_values=(FAKE_KEY,))
        worker.signals.error.connect(messages.append)
        with self.assertLogs("threads_trend_hunter.ui.worker", level="ERROR") as logs:
            worker.run()

        output = "\n".join(logs.output)
        self.assertEqual(len(messages), 1)
        self.assertNotIn(FAKE_KEY, messages[0])
        self.assertNotIn(FAKE_KEY, output)
        self.assertIn("RuntimeError", output)
        self.assertNotIn("Traceback", messages[0])


if __name__ == "__main__":
    unittest.main()
