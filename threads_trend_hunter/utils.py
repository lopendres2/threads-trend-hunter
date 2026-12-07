"""Small, dependency-free helpers shared by the backend and the UI."""

from __future__ import annotations

import html
import json
import math
import re
from datetime import datetime, timezone
from typing import Any

UTC = timezone.utc


def utcnow() -> datetime:
    """Naive UTC datetime.

    SQLite does not preserve timezone information, so the whole application
    stores naive UTC values.  Conversion to the user's local timezone happens
    only at the UI boundary.
    """
    return datetime.now(UTC).replace(tzinfo=None)


def as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


def parse_datetime(value: Any) -> datetime | None:
    """Parse ISO-8601 / Threads timestamp values into naive UTC."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return as_utc(value)
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=UTC).replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return parse_datetime(int(text))
    # Threads returns e.g. 2023-10-17T05:42:03+0000 (no colon in offset)
    if re.search(r"[+-]\d{4}$", text):
        text = text[:-2] + ":" + text[-2:]
    text = text.replace("Z", "+00:00")
    try:
        return as_utc(datetime.fromisoformat(text))
    except ValueError:
        for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(text, fmt)
            except ValueError:
                continue
    return None


def safe_int(value: Any, default: int | None = None) -> int | None:
    if value is None or value == "":
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def clean_text(value: Any) -> str:
    if value is None:
        return ""
    text = html.unescape(str(value))
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def json_loads(value: Any, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def age_hours(published_at: datetime | None, now: datetime | None = None) -> float:
    if published_at is None:
        return 24.0
    reference = now or utcnow()
    published = as_utc(published_at)
    if published is None:
        return 24.0
    return max((reference - published).total_seconds() / 3600.0, 0.0)


def format_count(value: int | None) -> str:
    if value is None:
        return "—"
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M".replace(".0M", "M")
    if value >= 1_000:
        return f"{value / 1_000:.1f}K".replace(".0K", "K")
    return str(value)


def format_age(published_at: datetime | None) -> str:
    hours = age_hours(published_at)
    if hours < 1:
        return f"{max(1, int(hours * 60))} мин"
    if hours < 24:
        return f"{int(hours)} ч"
    days = int(hours // 24)
    if days < 30:
        return f"{days} дн"
    return f"{days // 30} мес"


def local_datetime(value: datetime | None) -> datetime | None:
    """Convert stored naive UTC to the machine's local timezone."""
    if value is None:
        return None
    return value.replace(tzinfo=UTC).astimezone()


def local_str(value: datetime | None, fmt: str = "%d.%m.%Y %H:%M") -> str:
    local = local_datetime(value)
    return local.strftime(fmt) if local else "—"


def clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def log_scale(value: float, ceiling: float) -> float:
    if value <= 0:
        return 0.0
    return math.log1p(value) / math.log1p(max(ceiling, 1))


def text_signature(text: str) -> str:
    """Rough n-gram signature used for duplicate / plagiarism checks."""
    normalized = re.sub(r"[^\w\s]", " ", text.lower())
    normalized = re.sub(r"\s+", " ", normalized).strip()
    words = normalized.split()
    if len(words) < 6:
        return normalized
    return " ".join(words[:12])


def ngram_overlap(left: str, right: str, n: int = 4) -> float:
    """Jaccard overlap of word n-grams (0..1)."""
    def grams(text: str) -> set[str]:
        words = re.findall(r"\w+", text.lower())
        if len(words) < n:
            return {" ".join(words)} if words else set()
        return {" ".join(words[i : i + n]) for i in range(len(words) - n + 1)}

    a, b = grams(left), grams(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)
