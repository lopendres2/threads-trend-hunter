#!/usr/bin/env python3
"""Rank Threads posts collected without Apify: clean -> Score -> top-5 -> context."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
RAW_FILE = HERE / "threads_raw_free.json"
RANKED_FILE = HERE / "threads_ranked.json"
TOP5_FILE = HERE / "threads_top5.json"
CONTEXT_FILE = HERE / "threads_context.txt"

SPAM_RE = re.compile(
    r"(промокод|распродажа|скидка\s*\d|купи\s+ссылк|заказать\s+в\s+лс|"
    r"discount|promo\s*code|giveaway|подпишись\s+и\s+получи|bit\.ly|t\.me/)",
    re.I,
)
URL_RE = re.compile(r"https?://", re.I)


def num(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def score(post: dict[str, Any]) -> int:
    return (
        num(post.get("likes"))
        + num(post.get("replies")) * 2
        + num(post.get("reposts")) * 3
    )


def is_spam(text: str) -> bool:
    return bool(SPAM_RE.search(text)) or len(URL_RE.findall(text)) > 2


def main() -> int:
    posts = json.loads(RAW_FILE.read_text(encoding="utf-8"))
    seen: set[str] = set()
    kept: list[dict[str, Any]] = []

    for post in posts:
        if not isinstance(post, dict):
            continue
        text = str(post.get("text") or "").strip()
        if len(text) < 8:
            continue
        key = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if key in seen or is_spam(text):
            continue
        seen.add(key)
        row = dict(post)
        row["text_content"] = text
        row["score"] = score(post)
        kept.append(row)

    kept.sort(key=lambda p: p["score"], reverse=True)
    top5 = kept[:5]
    context = "\n---\n".join(p["text_content"] for p in top5)

    RANKED_FILE.write_text(
        json.dumps(kept, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    TOP5_FILE.write_text(
        json.dumps(top5, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    CONTEXT_FILE.write_text(context, encoding="utf-8")

    print(f"После очистки: {len(kept)} постов")
    print("\n=== ТОП-5 ПО ФОРМУЛЕ Score ===")
    for i, post in enumerate(top5, 1):
        print(
            f"{i}. score={post['score']} "
            f"(♥{post['likes']} / 💬{post['replies']} / 🔁{post['reposts']}) "
            f"@{post['author']}"
        )
        print(f"   {post['text_content'][:180].replace(chr(10), ' ')}")
    print(f"\nТоп-5: {TOP5_FILE}")
    print(f"Контекст для LLM: {CONTEXT_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
