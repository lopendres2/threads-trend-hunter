"""Explainable, deterministic trend scoring and topic classification.

The scores are intentionally local and deterministic.  AI can add context
later, but a failed API key must never break ranking.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..utils import age_hours, clamp, log_scale, parse_datetime, utcnow

TOPIC_KEYWORDS: dict[str, tuple[str, ...]] = {
    "вязание": (
        "вяза", "вяж", "вяз", "крюч", "спиц", "пряж", "петл", "ряд", "схем",
        "knit", "crochet", "yarn", "amigurumi", "амигуруми", "мотив",
    ),
    "сумки": (
        "сумк", "шоппер", "авоськ", "bag", "клатч", "рюкзак", "кошел",
    ),
    "одежда": (
        "свитер", "кардиган", "джемпер", "платье", "топ", "жилет", "шарф",
        "шапк", "носок", "вареж", "перчат", "пальто", "юбк", "одежд",
    ),
    "аксессуары": (
        "аксессуар", "брелок", "украшен", "серьг", "брош", "ободок", "чокер",
        "игрушк", "кукл", "декор", "цвет",
    ),
    "handmade": (
        "handmade", "хендмейд", "ручная работа", "рукодел", "творчеств",
        "мастер", "издели", "мк", "мастер-класс", "своими руками", "хенд мейд",
    ),
    "закулисье": (
        "процесс", "закулись", "мастерск", "будни", "ошибк", "распустил",
        "перевяза", "начала", "закончила", "вдохнов", "истори", "первый",
        "лично", "мой опыт", "устал", "ночь", "дедлайн",
    ),
    "продажи": (
        "прода", "заказ", "цен", "купить", "доставк", "готовое", "в наличии",
        "предзаказ", "оплат", "shop", "магазин", "принимаю заказы",
    ),
    "вдохновение": (
        "идея", "тренд", "вдохнов", "показ", "образ", "сочет", "стил",
        "подборк", "референс", "настроен", "эстетик", "красив",
    ),
    "смежное": (
        "уют", "осень", "зим", "весн", "лет", "медленн", "slow", "ритуал",
        "дом", "кофе", "книг", "сериал", "кот", "музык", "отдых", "баланс",
        "минимализм", "гардероб", "мода", "дизайн", "подарок",
    ),
}

TOPIC_LABELS = {
    "вязание": "Вязание",
    "сумки": "Сумки",
    "одежда": "Одежда",
    "аксессуары": "Аксессуары",
    "handmade": "Handmade",
    "закулисье": "Закулисье",
    "продажи": "Продажи",
    "вдохновение": "Вдохновение",
    "смежное": "Смежные темы",
    "другое": "Другое",
}

MAIN_TOPICS = {"вязание", "сумки", "одежда", "аксессуары", "handmade"}
SALES_TOPICS = {"продажи"}

SPAM_RE = re.compile(
    r"(промокод|распродажа|скидка\s*\d|купи\s+ссылк|заказать\s+в\s+лс|"
    r"discount|promo\s*code|giveaway|подпишись\s+и\s+получи|bit\.ly|t\.me/)",
    re.I,
)
LINK_RE = re.compile(r"https?://", re.I)
QUESTION_RE = re.compile(r"\?|как|почему|кто|что|а вы|девочки|расскажите|поделитесь", re.I)
PERSONAL_RE = re.compile(r"\bя\b|\bмой\b|\bмоя\b|\bменя\b|\bмне\b|начала|решила|сделала", re.I)
DIALOG_RE = re.compile(r"\bдавайте\b|\bкто\b|\bа вы\b|\bпокажите\b|\bделитесь\b|\bсогласны\b", re.I)


@dataclass(slots=True)
class ScoreResult:
    topic: str
    relevance: float
    virality: float
    trend_score: float
    confidence: str
    reasons: list[str]
    components: dict[str, Any] = field(default_factory=dict)


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def keyword_hits(text: str, keywords: tuple[str, ...]) -> int:
    normalized = normalize_text(text)
    return sum(1 for keyword in keywords if keyword in normalized)


def classify_topic(text: str, topic_tag: str = "") -> str:
    """Classify a post topic.

    A known explicit ``topic_tag`` is authoritative and wins over keyword
    heuristics. Unknown or empty tags keep the previous text-based behaviour.
    """
    tag = normalize_text(topic_tag)
    if tag in TOPIC_LABELS:
        return tag

    haystack = f"{text} {topic_tag}"
    scores: dict[str, int] = {}
    for topic, keywords in TOPIC_KEYWORDS.items():
        score = keyword_hits(haystack, keywords)
        if score:
            scores[topic] = score
    if not scores:
        return "другое"

    # Products are more useful as a topic than the generic craft.  A post about
    # a knitted bag belongs in "сумки" even when it mentions "вязание" twice.
    product_scores = {
        topic: scores[topic] for topic in ("сумки", "одежда", "аксессуары") if topic in scores
    }
    if product_scores:
        return max(product_scores, key=lambda item: product_scores[item])

    priority = {
        "закулисье": 1.25,
        "продажи": 1.15,
        "handmade": 1.0,
        "вязание": 0.9,
        "вдохновение": 0.9,
        "смежное": 0.7,
    }
    return max(scores, key=lambda item: scores[item] * priority.get(item, 1.0))


def is_spam(text: str) -> bool:
    return bool(SPAM_RE.search(text or "")) or len(LINK_RE.findall(text or "")) > 2


def relevance_score(text: str, topic: str, source_keyword: str = "") -> tuple[float, list[str]]:
    normalized = normalize_text(text)
    reasons: list[str] = []
    score = 8.0

    main_hits = keyword_hits(normalized, TOPIC_KEYWORDS["вязание"]) + keyword_hits(
        normalized, TOPIC_KEYWORDS["handmade"]
    )
    if main_hits:
        score += min(38.0, main_hits * 7.0)
        reasons.append("прямое попадание в нишу")

    adjacent_topics = ("сумки", "одежда", "аксессуары", "закулисье", "вдохновение", "смежное")
    adjacent_hits = sum(keyword_hits(normalized, TOPIC_KEYWORDS[item]) for item in adjacent_topics)
    if adjacent_hits:
        score += min(24.0, adjacent_hits * 4.0)
        reasons.append("есть смежная тема для адаптации")

    if source_keyword and keyword_hits(normalized, (source_keyword.lower(),)):
        score += 5.0

    if QUESTION_RE.search(text or ""):
        score += 7.0
        reasons.append("вовлекает через вопрос")
    if PERSONAL_RE.search(text or ""):
        score += 5.0
        reasons.append("личная подача")
    if DIALOG_RE.search(text or ""):
        score += 4.0
        reasons.append("приглашает к диалогу")
    if 25 <= len(text or "") <= 320:
        score += 4.0
    if topic in MAIN_TOPICS:
        score += 5.0
    if is_spam(text or ""):
        score -= 30.0
        reasons.append("рекламный шум")
    if not normalized:
        score = 0.0

    return round(clamp(score), 1), reasons


ENGAGEMENT_WEIGHTS: dict[str, float] = {
    "likes": 1.0,
    "replies": 2.2,
    "reposts": 3.0,
    "quotes": 2.2,
}
VIEWS_WEIGHT = 0.02


def engagement_actions(
    likes: int | None,
    replies: int | None,
    reposts: int | None,
    quotes: int | None,
) -> float:
    """Weighted actions without views — the single source for engagement/ER."""
    return (
        (likes or 0) * ENGAGEMENT_WEIGHTS["likes"]
        + (replies or 0) * ENGAGEMENT_WEIGHTS["replies"]
        + (reposts or 0) * ENGAGEMENT_WEIGHTS["reposts"]
        + (quotes or 0) * ENGAGEMENT_WEIGHTS["quotes"]
    )


def weighted_engagement(
    likes: int | None,
    replies: int | None,
    reposts: int | None,
    quotes: int | None,
    views: int | None,
) -> float:
    """Absolute weighted engagement including views (scale/virality input)."""
    return engagement_actions(likes, replies, reposts, quotes) + (views or 0) * VIEWS_WEIGHT


def _weighted_engagement(
    likes: int | None,
    replies: int | None,
    reposts: int | None,
    quotes: int | None,
    views: int | None,
) -> float:
    """Backward-compatible alias for :func:`weighted_engagement`."""
    return weighted_engagement(likes, replies, reposts, quotes, views)


SNAPSHOT_MIN_INTERVAL_HOURS = 0.25
SNAPSHOT_MAX_AGE_HOURS = 48.0
SNAPSHOT_RECENCY_HALF_LIFE_HOURS = 24.0


def lifetime_velocity(
    *,
    likes: int | None,
    replies: int | None,
    reposts: int | None,
    quotes: int | None,
    views: int | None,
    published_at: datetime | None,
    now: datetime | None = None,
) -> float:
    """Engagement per hour over the whole lifetime of a post."""
    weighted = weighted_engagement(likes, replies, reposts, quotes, views)
    reference = parse_datetime(now) or utcnow()
    published = parse_datetime(published_at)
    age = max(age_hours(published, reference), 0.75)
    return weighted / age


def recency_decay(age: float) -> float:
    """Exponential decay for the age of the latest snapshot.

    The value is 1.0 at the snapshot time, 0.5 after one day and 0.25 after
    two days.  It is only applied to snapshot-based velocity.
    """
    if age <= 0:
        return 1.0
    return 0.5 ** (age / SNAPSHOT_RECENCY_HALF_LIFE_HOURS)


def snapshot_engagement(snapshot: Any) -> float:
    """Weighted engagement stored in a snapshot.

    ``TrendSnapshot`` does not persist quotes, so they default to zero for
    database snapshots while remaining supported for callers that provide them.
    """
    return weighted_engagement(
        getattr(snapshot, "likes", None),
        getattr(snapshot, "replies", None),
        getattr(snapshot, "reposts", None),
        getattr(snapshot, "quotes", None),
        getattr(snapshot, "views", None),
    )


def _snapshot_time(snapshot: Any) -> datetime | None:
    """Parse a snapshot timestamp into naive UTC, or ``None`` if invalid."""
    return parse_datetime(getattr(snapshot, "captured_at", None))


def engagement_velocity(
    snapshots: Sequence[Any],
    *,
    likes: int | None = None,
    replies: int | None = None,
    reposts: int | None = None,
    quotes: int | None = None,
    views: int | None = None,
    published_at: datetime | None = None,
    now: datetime | None = None,
) -> float:
    """Engagement growth per hour from the two latest snapshots.

    The delta between the two most recent snapshots is divided by their time
    interval and scaled by :func:`recency_decay` for the latest snapshot age.

    Falls back to :func:`lifetime_velocity` when there are fewer than two
    snapshots, the interval is below 15 minutes, the latest snapshot is older
    than 48 hours, or a timestamp is invalid/in the future.  Missing history is
    therefore not reported as zero velocity.
    """
    fallback = lifetime_velocity(
        likes=likes,
        replies=replies,
        reposts=reposts,
        quotes=quotes,
        views=views,
        published_at=published_at,
        now=now,
    )
    points = [
        snapshot
        for snapshot in (snapshots or ())
        if _snapshot_time(snapshot) is not None
    ]
    if len(points) < 2:
        return fallback

    points.sort(key=lambda snapshot: _snapshot_time(snapshot) or datetime.min)
    previous, latest = points[-2], points[-1]
    previous_at = _snapshot_time(previous)
    latest_at = _snapshot_time(latest)
    if previous_at is None or latest_at is None:
        return fallback
    reference = parse_datetime(now) or utcnow()
    interval = (latest_at - previous_at).total_seconds() / 3600.0
    age = (reference - latest_at).total_seconds() / 3600.0

    if (
        interval < SNAPSHOT_MIN_INTERVAL_HOURS
        or age < 0
        or age > SNAPSHOT_MAX_AGE_HOURS
    ):
        return fallback

    delta = snapshot_engagement(latest) - snapshot_engagement(previous)
    if delta <= 0:
        return 0.0
    return (delta / interval) * recency_decay(age)


SCALE_CEIL = 50000.0
VEL_CEIL = 2000.0
ER_TARGET = 0.20
FRESHNESS_TAU_HOURS = 72.0
ER_MIN_VIEWS = 50

VIRALITY_WEIGHTS: dict[str, float] = {
    "scale": 0.35,
    "velocity": 0.30,
    "freshness": 0.10,
    "er": 0.25,
}


def _unit(value: float | None) -> float:
    """Clamp a component to 0..1 and neutralise NaN/inf values."""
    if value is None:
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(number):
        return 0.0
    if number == math.inf:
        return 1.0
    if number == -math.inf:
        return 0.0
    return clamp(number, 0.0, 1.0)


def engagement_rate(
    likes: int | None,
    replies: int | None,
    reposts: int | None,
    quotes: int | None,
    views: int | None,
) -> float | None:
    """Weighted actions per view, or ``None`` when views are insufficient."""
    if views is None:
        return None
    try:
        if not math.isfinite(views) or views < ER_MIN_VIEWS:
            return None
    except (TypeError, ValueError):
        return None
    return engagement_actions(likes, replies, reposts, quotes) / float(views)


def effective_virality_weights(has_er: bool) -> dict[str, float]:
    """Weights for available components, renormalised when ER is absent."""
    weights = dict(VIRALITY_WEIGHTS)
    if not has_er:
        weights.pop("er")
        total = sum(weights.values())
        weights = {name: weight / total for name, weight in weights.items()}
    return weights


def virality_components(
    *,
    likes: int | None,
    replies: int | None,
    reposts: int | None,
    quotes: int | None,
    views: int | None,
    published_at: datetime | None,
    now: datetime | None = None,
    snapshots: Sequence[Any] | None = None,
) -> dict[str, Any]:
    """Normalised virality components and the weights used to combine them."""
    reference = parse_datetime(now) or utcnow()
    published = parse_datetime(published_at)
    age = age_hours(published, reference)

    if not any(value is not None for value in (likes, replies, reposts, quotes, views)):
        signal_age = max(age, 0.75)
        freshness = max(0.0, 1.0 - signal_age / (24 * 30))
        return {
            "mode": "no_metrics",
            "scale": 0.0,
            "velocity": 0.0,
            "freshness": round(freshness, 4),
            "er": None,
            "weights": {},
        }

    weighted = weighted_engagement(likes, replies, reposts, quotes, views)
    velocity = engagement_velocity(
        snapshots or (),
        likes=likes,
        replies=replies,
        reposts=reposts,
        quotes=quotes,
        views=views,
        published_at=published,
        now=reference,
    )
    rate = engagement_rate(likes, replies, reposts, quotes, views)

    scale_component = _unit(log_scale(max(weighted, 0.0), SCALE_CEIL))
    velocity_component = _unit(log_scale(max(velocity, 0.0), VEL_CEIL))
    freshness_component = _unit(math.exp(-age / FRESHNESS_TAU_HOURS))
    er_component = (
        None if rate is None else _unit(rate / ER_TARGET)
    )
    weights = effective_virality_weights(er_component is not None)

    return {
        "mode": "metrics",
        "scale": round(scale_component, 4),
        "velocity": round(velocity_component, 4),
        "freshness": round(freshness_component, 4),
        "er": None if er_component is None else round(er_component, 4),
        "weights": {name: round(weight, 4) for name, weight in weights.items()},
    }


def virality_breakdown(
    *,
    likes: int | None,
    replies: int | None,
    reposts: int | None,
    quotes: int | None,
    views: int | None,
    published_at: datetime | None,
    search_rank: int | None = None,
    now: datetime | None = None,
    snapshots: Sequence[Any] | None = None,
) -> tuple[float, str, dict[str, Any]]:
    """Virality score, confidence and the components explaining the score."""
    reference = parse_datetime(now) or utcnow()
    published = parse_datetime(published_at)
    age = age_hours(published, reference)

    if not any(value is not None for value in (likes, replies, reposts, quotes, views)):
        # Public keyword search returns no engagement counters.  Do not invent
        # them: rank by the API's TOP order, recency and mark confidence low.
        signal_age = max(age, 0.75)
        rank_signal = 22.0 if search_rank is None else max(4.0, 30.0 - search_rank * 0.55)
        freshness = 16.0 * max(0.0, 1.0 - signal_age / (24 * 30))
        components = virality_components(
            likes=likes,
            replies=replies,
            reposts=reposts,
            quotes=quotes,
            views=views,
            published_at=published,
            now=reference,
        )
        return round(clamp(rank_signal + freshness), 1), "low", components

    components = virality_components(
        likes=likes,
        replies=replies,
        reposts=reposts,
        quotes=quotes,
        views=views,
        published_at=published,
        now=reference,
        snapshots=snapshots,
    )
    weights = effective_virality_weights(components["er"] is not None)
    raw = 100.0 * sum(
        weight * _unit(components.get(name))
        for name, weight in weights.items()
    )

    if all(value is not None for value in (likes, replies, reposts)):
        confidence = "high" if age <= 24 * 14 else "medium"
    else:
        confidence = "medium"
    return round(clamp(raw), 1), confidence, components


def virality_score(
    *,
    likes: int | None,
    replies: int | None,
    reposts: int | None,
    quotes: int | None,
    views: int | None,
    published_at: datetime | None,
    search_rank: int | None = None,
    now: datetime | None = None,
    snapshots: Sequence[Any] | None = None,
) -> tuple[float, str]:
    """Backward-compatible virality tuple ``(score, confidence)``."""
    score, confidence, _ = virality_breakdown(
        likes=likes,
        replies=replies,
        reposts=reposts,
        quotes=quotes,
        views=views,
        published_at=published_at,
        search_rank=search_rank,
        now=now,
        snapshots=snapshots,
    )
    return score, confidence


def score_post(
    text: str,
    topic_tag: str = "",
    source_keyword: str = "",
    *,
    likes: int | None = None,
    replies: int | None = None,
    reposts: int | None = None,
    quotes: int | None = None,
    views: int | None = None,
    published_at: datetime | None = None,
    search_rank: int | None = None,
    now: datetime | None = None,
    snapshots: Sequence[Any] | None = None,
) -> ScoreResult:
    topic = classify_topic(text, topic_tag)
    relevance, reasons = relevance_score(text, topic, source_keyword)
    virality, confidence, components = virality_breakdown(
        likes=likes,
        replies=replies,
        reposts=reposts,
        quotes=quotes,
        views=views,
        published_at=published_at,
        search_rank=search_rank,
        now=now,
        snapshots=snapshots,
    )
    trend = clamp(virality * 0.58 + relevance * 0.42)
    return ScoreResult(
        topic=topic,
        relevance=round(relevance, 1),
        virality=round(virality, 1),
        trend_score=round(trend, 1),
        confidence=confidence,
        reasons=reasons,
        components=components,
    )


def classify_format(text: str) -> str:
    normalized = normalize_text(text)
    if not normalized:
        return "без текста"
    if "?" in normalized:
        return "вопрос / диалог"
    if re.search(r"\b(совет|лайфхак|способ|как сделать|инструкц|чек-лист|подборк)\b", normalized):
        return "польза / подборка"
    if re.search(r"\b(процесс|закулись|начала|закончила|распустил|ошибк|мастерск|день)\b", normalized):
        return "процесс / закулисье"
    if re.search(r"\b(готово|издели|связала|сшила|показ|результат|работ)\b", normalized):
        return "витрина изделия"
    if re.search(r"\b(шутк|смешн|юмор|мем|не могу|опять|руки)\b", normalized):
        return "юмор / наблюдение"
    return "личная история"


def best_value(values: list[int | None]) -> int:
    return max((value or 0) for value in values) if values else 0


def describe_metrics(
    likes: int | None,
    replies: int | None,
    reposts: int | None,
    views: int | None,
    quotes: int | None = None,
) -> dict[str, Any]:
    return {
        "likes": likes,
        "replies": replies,
        "reposts": reposts,
        "quotes": quotes,
        "views": views,
        "engagement_actions": engagement_actions(likes, replies, reposts, quotes),
        "engagement": weighted_engagement(likes, replies, reposts, quotes, views),
        "has_metrics": any(
            value is not None for value in (likes, replies, reposts, quotes, views)
        ),
    }
