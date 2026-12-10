"""Remember Threads API rate-limit windows in existing app settings.

No schema change is required: the window and the last documented rate-limit
headers are stored in ``app_settings``.  Services record a 429 when they see
it, and the scheduler uses the remaining time to pause real API jobs instead
of hammering Meta.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

from ..integrations.threads_api import (
    RateLimitInfo,
    ThreadsAPIError,
    describe_api_error,
)
from ..utils import as_utc, parse_datetime, utcnow

log = logging.getLogger("threads_trend_hunter.rate_limits")

RATE_LIMIT_UNTIL_KEY = "threads_rate_limited_until"
RATE_LIMIT_SNAPSHOT_KEY = "threads_rate_limit_snapshot"
DEFAULT_PAUSE_SECONDS = 60


def note_rate_limit(settings, exc: BaseException) -> None:
    """Persist the pause window when ``exc`` is a Threads rate-limit error."""
    if not isinstance(exc, ThreadsAPIError) or not exc.is_rate_limited:
        return
    try:
        until = exc.resume_at or (
            utcnow() + timedelta(seconds=DEFAULT_PAUSE_SECONDS)
        )
        info: RateLimitInfo | None = exc.rate_limit
        snapshot = info.as_dict() if info is not None else {}
        snapshot.update(
            {
                "status_code": exc.status_code,
                "error_code": exc.error_code,
                "retry_after": exc.retry_after,
                "recorded_at": utcnow().isoformat(),
            }
        )
        settings.set_many(
            {
                RATE_LIMIT_UNTIL_KEY: until.isoformat(),
                RATE_LIMIT_SNAPSHOT_KEY: json.dumps(
                    snapshot, ensure_ascii=False, default=str
                ),
            }
        )
        log.warning(
            "Threads API: пауза до %s (%s)",
            until.isoformat(timespec="seconds"),
            describe_api_error(exc),
        )
    except Exception:  # noqa: BLE001 - never mask the original API error
        log.warning("Не удалось сохранить окно rate-limit Threads API", exc_info=True)


def rate_limit_remaining(
    settings, *, now: datetime | None = None
) -> float:
    """Seconds until the recorded rate-limit window ends (0 if none)."""
    try:
        until = parse_datetime(settings.get(RATE_LIMIT_UNTIL_KEY))
    except Exception:  # noqa: BLE001 - a bad/corrupt setting must not block
        return 0.0
    if until is None:
        return 0.0
    remaining = (as_utc(until) - as_utc(now or utcnow())).total_seconds()
    return max(0.0, remaining)
