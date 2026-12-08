"""Explainable, deterministic trend scoring and topic classification.

The scores are intentionally local and deterministic.  AI can add context
later, but a failed API key must never break ranking.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..utils import age_hours, clamp, log_scale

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
) -> tuple[float, str]:
    has_metrics = any(value is not None for value in (likes, replies, reposts, quotes, views))
    age = max(age_hours(published_at, now), 0.75)

    if not has_metrics:
        # Public keyword search returns no engagement counters.  Do not invent
        # them: rank by the API's TOP order, recency and mark confidence low.
        rank_signal = 22.0 if search_rank is None else max(4.0, 30.0 - search_rank * 0.55)
        freshness = 16.0 * max(0.0, 1.0 - age / (24 * 30))
        return round(clamp(rank_signal + freshness), 1), "low"

    weighted = _weighted_engagement(likes, replies, reposts, quotes, views)
    velocity = weighted / age
    raw = (
        log_scale(weighted, 15000.0) * 56.0
        + log_scale(velocity, 1200.0) * 44.0
    )
    if age <= 24:
        raw *= 1.10
    elif age <= 72:
        raw *= 1.05
    elif age > 24 * 30:
        raw *= 0.88

    if all(value is not None for value in (likes, replies, reposts)):
        confidence = "high" if age <= 24 * 14 else "medium"
    else:
        confidence = "medium"
    return round(clamp(raw), 1), confidence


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
) -> ScoreResult:
    topic = classify_topic(text, topic_tag)
    relevance, reasons = relevance_score(text, topic, source_keyword)
    virality, confidence = virality_score(
        likes=likes,
        replies=replies,
        reposts=reposts,
        quotes=quotes,
        views=views,
        published_at=published_at,
        search_rank=search_rank,
        now=now,
    )
    trend = clamp(virality * 0.58 + relevance * 0.42)
    return ScoreResult(
        topic=topic,
        relevance=round(relevance, 1),
        virality=round(virality, 1),
        trend_score=round(trend, 1),
        confidence=confidence,
        reasons=reasons,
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
