#!/usr/bin/env python3
"""Threads knitting content pipeline: Apify -> local ranking -> LLM -> output_posts.txt."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

try:
    from apify_client import ApifyClient
except ImportError:
    sys.exit("Missing dependency: pip install apify-client")

HERE = Path(__file__).resolve().parent
# Проверенный актор: ~$0.0025/пост + $0.02 за запуск на FREE-плане Apify.
# 4 ключевых слова × 50 постов ≈ $0.52, укладывается в бесплатный кредит $5/мес.
ACTOR = "futurizerush/meta-threads-scraper"
KEYWORDS = ["вязание", "спицы", "крючок", "пряжа"]
EXPANDED_KEYWORDS = KEYWORDS + ["вязать", "#вязание", "#спицы", "#крючок", "#пряжа"]
OUTPUT_FILE = HERE / "output_posts.txt"
RAW_FILE = HERE / "threads_raw.json"
TOP5_FILE = HERE / "threads_top5.json"
CONTEXT_FILE = HERE / "threads_context.txt"

SYSTEM_PROMPT = """Ты — эксперт по контент-маркетингу в нише «вязание». Ниже приведены 5 самых популярных постов из Threads по теме «вязание». Проанализируй их общие черты (например, структуру заголовка, эмоциональную окраску, вовлечение через вопросы, визуальные подсказки).

Задача:
1. Кратко изложи 2–3 закономерности, которые делают эти посты популярными.
2. На основе этих закономерностей сгенерируй 3 новых поста для Threads на тему вязания. Стиль — расслабленный и естественный, с эмодзи, длина каждого поста — не более 200 символов.

Формат ответа: сначала закономерности, затем три поста, каждый на отдельной строке с префиксом «Пост 1:», «Пост 2:», «Пост 3:»."""

SPAM_RE = re.compile(
    r"(промокод|скидка|распродажа|купить|заказ|доставка|цена|referral|"
    r"discount|promo|giveaway|follow me|подпишись|bit\.ly|t\.me/)",
    re.I,
)
LINK_RE = re.compile(r"https?://", re.I)


def log(msg: str) -> None:
    print(msg, flush=True)


def num(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def text_of(item: dict[str, Any]) -> str:
    for key in ("text", "text_content", "content", "caption"):
        if isinstance(item.get(key), str) and item[key].strip():
            return item[key].strip()
    return ""


def engagement(item: dict[str, Any]) -> int:
    likes = num(item.get("likes", item.get("like_count")))
    replies = num(item.get("replies", item.get("reply_count")))
    reposts = num(item.get("reposts", item.get("repost_count")))
    return likes + replies * 2 + reposts * 3


def fetch_items(token: str, keywords: list[str], max_posts: int = 50) -> list[dict[str, Any]]:
    client = ApifyClient(token)
    # Схема futurizerush/meta-threads-scraper: mode, keywords, max_posts, search_filter.
    run_input = {
        "mode": "search",
        "keywords": keywords,
        "max_posts": max_posts,
        "search_filter": "top",
    }
    cap = Decimal(os.getenv("APIFY_MAX_CHARGE_USD", "1"))
    last_error: Exception | None = None
    for attempt in (1, 2):
        try:
            log(f"[Apify] запуск actor={ACTOR}, попытка {attempt}/2, keywords={keywords}")
            run = client.actor(ACTOR).call(run_input=run_input, max_total_charge_usd=cap)
            items = list(client.dataset(run["defaultDatasetId"]).iterate_items())
            log(f"[Apify] получено постов: {len(items)}")
            return items
        except Exception as exc:  # noqa: BLE001 - retry once per instruction
            last_error = exc
            log(f"[Apify] ошибка: {exc!r}; повтор через 3 с")
            if attempt == 1:
                time.sleep(3)
    raise RuntimeError(f"Apify failed after 2 attempts: {last_error!r}")


def clean_and_rank(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    kept: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        text = text_of(item)
        if len(text) < 8:
            continue
        fingerprint = hashlib.sha256(
            f"{text}|{item.get('postUrl', item.get('postCode', ''))}".encode("utf-8")
        ).hexdigest()
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        if SPAM_RE.search(text) or len(LINK_RE.findall(text)) > 2:
            continue
        row = dict(item)
        row["text_content"] = text
        row["score"] = engagement(item)
        kept.append(row)
    kept.sort(key=lambda r: r["score"], reverse=True)
    return kept


def build_context(top5: list[dict[str, Any]]) -> str:
    return "\n---\n".join(row["text_content"] for row in top5)


def llm_generate(context: str) -> str | None:
    """Return generated posts, or None when no LLM key is configured."""
    api_key = os.getenv("OPENAI_API_KEY") or os.getenv("OPENROUTER_API_KEY") or os.getenv("LLM_API_KEY")
    if not api_key:
        return None
    model = os.getenv("OPENAI_MODEL", "openrouter/free")
    base_url = os.getenv("OPENAI_BASE_URL", "https://openrouter.ai/api/v1")
    user_prompt = f"Ниже приведены популярные посты:\n{context}"
    try:
        from openai import OpenAI  # type: ignore

        response = OpenAI(api_key=api_key, base_url=base_url).chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.8,
        )
        return response.choices[0].message.content or ""
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001
        log(f"[LLM] ошибка: {exc!r}")
        return None

    import openai  # type: ignore

    openai.api_key = api_key
    response = openai.ChatCompletion.create(
        model=model,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.8,
    )
    return response["choices"][0]["message"]["content"]


def load_token() -> str | None:
    """Read Apify token from env or a local secret file, never from chat."""
    for name in ("APIFY_API_TOKEN", "APIFY_TOKEN"):
        if os.getenv(name):
            return os.environ[name]
    home = Path.home()
    token_file = home / ".config" / "apify" / "token"
    if token_file.is_file():
        value = token_file.read_text(encoding="utf-8").strip()
        if value:
            return value
    env_file = home / ".config" / "apify.env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() in ("APIFY_API_TOKEN", "APIFY_TOKEN"):
                value = value.strip().strip('"').strip("'")
                if value:
                    return value
    return None


def main() -> int:
    token = load_token()
    if not token:
        log("ERROR: токен Apify не найден. Укажите APIFY_API_TOKEN/APIFY_TOKEN в окружении "
            "или сохраните токен в ~/.config/apify/token (chmod 600).")
        return 1

    items = fetch_items(token, KEYWORDS)
    if not items:
        log("[Apify] пусто, расширяем ключевые слова")
        items = fetch_items(token, EXPANDED_KEYWORDS)

    ranked = clean_and_rank(items)
    log(f"[Filter] после очистки: {len(ranked)} постов")
    if len(ranked) < 5:
        log("[Filter] менее 5 постов — расширяем ключевые слова и повторяем сбор")
        more = fetch_items(token, EXPANDED_KEYWORDS)
        ranked = clean_and_rank(items + more)
        log(f"[Filter] после расширения: {len(ranked)} постов")
    if not ranked:
        log("ERROR: не осталось постов после очистки")
        return 1

    top5 = ranked[:5]
    RAW_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    TOP5_FILE.write_text(json.dumps(top5, ensure_ascii=False, indent=2), encoding="utf-8")
    context = build_context(top5)
    CONTEXT_FILE.write_text(context, encoding="utf-8")

    log("\n=== ТОП-5 ПОСТОВ (Score) ===")
    for idx, row in enumerate(top5, 1):
        log(f"{idx}. score={row['score']} | {row['text_content'][:160].replace(chr(10), ' ')}")
    log("==============================\n")

    generated = llm_generate(context)
    if generated:
        OUTPUT_FILE.write_text(generated.strip() + "\n", encoding="utf-8")
    else:
        OUTPUT_FILE.write_text(
            "LLM-ключ не задан (OPENAI_API_KEY/OPENROUTER_API_KEY/LLM_API_KEY). Контекст топ-5 сохранён "
            "в threads_context.txt; передайте его агенту для генерации.\n",
            encoding="utf-8",
        )
    log("Готово")
    log(f"Файл с результатами: {OUTPUT_FILE}")
    log(f"Контекст топ-5: {CONTEXT_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
