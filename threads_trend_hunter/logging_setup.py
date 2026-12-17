"""Rotating file logging plus a small in-memory buffer for the Settings page."""

from __future__ import annotations

import logging
from collections import deque
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .integrations.threads_api import redact_secrets

_BUFFER: deque[str] = deque(maxlen=400)


class RedactingFilter(logging.Filter):
    """Last-line defence: no token/secret reaches a log file or UI buffer."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            safe_message = redact_secrets(record.getMessage())
            record.msg = safe_message
            record.args = ()
            if record.exc_info:
                record.exc_text = redact_secrets(
                    logging.Formatter().formatException(record.exc_info)
                )
            elif record.exc_text:
                record.exc_text = redact_secrets(record.exc_text)
            if record.stack_info:
                record.stack_info = redact_secrets(record.stack_info)
        except Exception:  # noqa: BLE001 - logging must never break the app
            pass
        return True


def _ensure_redaction_filter(target: logging.Filterer) -> None:
    if not any(isinstance(item, RedactingFilter) for item in target.filters):
        target.addFilter(RedactingFilter())


class BufferHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            _BUFFER.append(self.format(record))
        except Exception:
            self.handleError(record)


def setup_logging(log_file: Path, level: int = logging.INFO) -> logging.Logger:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("threads_trend_hunter")
    logger.setLevel(level)
    if logger.handlers:
        _ensure_redaction_filter(logger)
        for handler in logger.handlers:
            _ensure_redaction_filter(handler)
        return logger

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler = RotatingFileHandler(
        log_file, maxBytes=2_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    _ensure_redaction_filter(file_handler)
    logger.addHandler(file_handler)

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    _ensure_redaction_filter(console)
    logger.addHandler(console)

    buffer_handler = BufferHandler()
    buffer_handler.setFormatter(formatter)
    _ensure_redaction_filter(buffer_handler)
    logger.addHandler(buffer_handler)
    _ensure_redaction_filter(logger)
    return logger


def recent_logs(limit: int = 200) -> list[str]:
    return list(_BUFFER)[-limit:]
