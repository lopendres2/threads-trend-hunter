"""Synthetic demo data and a clearly-labelled offline publishing simulator."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from ..utils import utcnow

DEMO_PROFILE = {
    "id": "demo-1001",
    "username": "demo_handmade_studio",
    "name": "Мастерская «Тёплые петли» (демо)",
    "threads_biography": (
        "Вяжу сумки, свитеры и маленькие уютные вещи. Показываю процесс, "
        "ошибки и закулисье. Иногда продаю."
    ),
    "threads_profile_picture_url": "",
    "is_verified": False,
    "followers_count": 1840,
}

_RAW_DEMO_POSTS: list[dict[str, Any]] = [
    {
        "author": "demo_knit_anna",
        "text": (
            "Связала сумку за три вечера и теперь не могу остановиться 😭 "
            "Показывать следующие цвета или вы уже устали от сумок?"
        ),
        "hours": 3,
        "likes": 12400,
        "replies": 486,
        "reposts": 950,
        "quotes": 73,
        "views": 128000,
        "topic": "сумки",
        "keyword": "вязаная сумка",
    },
    {
        "author": "demo_yarn_diary",
        "text": (
            "Девочки, а вы тоже вяжете в отпуске? Я взяла с собой три клубка "
            "и один свитер. Муж считает, что это перебор 😅"
        ),
        "hours": 7,
        "likes": 8900,
        "replies": 612,
        "reposts": 410,
        "quotes": 38,
        "views": 74000,
        "topic": "закулисье",
        "keyword": "вязание",
    },
    {
        "author": "demo_slow_craft",
        "text": (
            "Распустила половину кардигана, потому что поняла: это не мой цвет. "
            "Три недели работы. Но зато теперь я точно знаю, что хочу. "
            "У вас было такое?"
        ),
        "hours": 12,
        "likes": 7600,
        "replies": 744,
        "reposts": 290,
        "quotes": 22,
        "views": 61000,
        "topic": "закулисье",
        "keyword": "вязание спицами",
    },
    {
        "author": "demo_style_notes",
        "text": (
            "Вязаные сумки снова в трендах, но носить их нужно правильно. "
            "Собрала три образа, которые реально работают каждый день."
        ),
        "hours": 20,
        "likes": 5300,
        "replies": 198,
        "reposts": 370,
        "quotes": 46,
        "views": 49000,
        "topic": "вдохновение",
        "keyword": "вязаная сумка",
    },
    {
        "author": "demo_humor_yarn",
        "text": (
            "Муж сказал, что двенадцатая сумка — это уже не хобби, а склад. "
            "Я сказала, что это коллекция. Кто прав? 😂"
        ),
        "hours": 36,
        "likes": 11100,
        "replies": 521,
        "reposts": 810,
        "quotes": 65,
        "views": 99000,
        "topic": "сумки",
        "keyword": "handmade",
    },
    {
        "author": "demo_knit_anna",
        "text": (
            "Почему вещи ручной работы стоят дорого? Давайте честно: "
            "вы платите не только за пряжу. Что для вас важнее — процесс или результат?"
        ),
        "hours": 48,
        "likes": 6900,
        "replies": 981,
        "reposts": 220,
        "quotes": 41,
        "views": 57000,
        "topic": "продажи",
        "keyword": "ручная работа",
    },
    {
        "author": "demo_cat_yarn",
        "text": (
            "Мой кот считает, что клубок — это его личный проект. "
            "Приходится вязать под наблюдением. У кого так же? 🐈‍⬛"
        ),
        "hours": 60,
        "likes": 4300,
        "replies": 365,
        "reposts": 190,
        "quotes": 17,
        "views": 38000,
        "topic": "смежное",
        "keyword": "пряжа",
    },
    {
        "author": "demo_slow_craft",
        "text": (
            "Показываю изнанку работы: узелки, примерки, три неудачных образца "
            "и один идеальный. Готовы к честному закулисью?"
        ),
        "hours": 78,
        "likes": 2700,
        "replies": 154,
        "reposts": 80,
        "quotes": 9,
        "views": 24000,
        "topic": "закулисье",
        "keyword": "вязание",
    },
    {
        "author": "demo_bags_lab",
        "text": (
            "Вязаная сумка к лету: какая пряжа не растянется и сколько времени "
            "реально уходит? Разбираю на пальцах, без магии."
        ),
        "hours": 100,
        "likes": 3900,
        "replies": 211,
        "reposts": 145,
        "quotes": 24,
        "views": 43000,
        "topic": "сумки",
        "keyword": "вязание крючком",
    },
    {
        "author": "demo_beginner_club",
        "text": (
            "Три ошибки начинающих вязальщиц, из-за которых вещь садится "
            "после первой стирки. Сохраните, чтобы не наступить на грабли."
        ),
        "hours": 130,
        "likes": 3200,
        "replies": 120,
        "reposts": 280,
        "quotes": 31,
        "views": 35000,
        "topic": "вязание",
        "keyword": "вязание спицами",
    },
    {
        "author": "demo_cozy_ritual",
        "text": (
            "Осенний ритуал: какао, сериал и один ряд. Потом ещё один. "
            "И ещё... Вязание — это медицинская процедура для нервов, я уверена."
        ),
        "hours": 160,
        "likes": 5800,
        "replies": 266,
        "reposts": 230,
        "quotes": 19,
        "views": 44000,
        "topic": "смежное",
        "keyword": "вязание",
    },
    {
        "author": "demo_market_notes",
        "text": (
            "Первый раз вышла на маркет с вязаными вещами. Страшно, волнительно "
            "и невероятно полезно. Рассказываю, сколько взяла и что поняла."
        ),
        "hours": 190,
        "likes": 2100,
        "replies": 180,
        "reposts": 52,
        "quotes": 11,
        "views": 19000,
        "topic": "продажи",
        "keyword": "handmade",
    },
    {
        "author": "demo_yarn_diary",
        "text": (
            "Люблю, когда изделие выглядит так, будто досталось из бабушкиного "
            "сундука, но связано вчера. Кто ещё любит этот «тёплый винтаж»?"
        ),
        "hours": 240,
        "likes": 4700,
        "replies": 230,
        "reposts": 170,
        "quotes": 21,
        "views": 39000,
        "topic": "вдохновение",
        "keyword": "вязание спицами",
    },
    {
        "author": "demo_bags_lab",
        "text": (
            "Показываю сумку, которую вязала 27 часов. Если посчитать по часам, "
            "похоже на лечение в санатории, только с крючком. Стоит ли показывать "
            "полный расчёт?"
        ),
        "hours": 312,
        "likes": 8400,
        "replies": 310,
        "reposts": 410,
        "quotes": 28,
        "views": 88000,
        "topic": "сумки",
        "keyword": "вязание крючком",
    },
    {
        "author": "demo_style_notes",
        "text": (
            "Если бы вязаный свитер был человеком, он бы точно был интровертом "
            "с большим сердцем. Согласны?"
        ),
        "hours": 420,
        "likes": 3600,
        "replies": 141,
        "reposts": 120,
        "quotes": 12,
        "views": 31000,
        "topic": "смежное",
        "keyword": "вязание",
    },
]

_DEMO_OWN_POSTS = [
    ("Вязала сумку в подарок и придумала новый узор. Показывать мастер-класс?", 5, 124, 18, 6, 2800),
    ("Три вечера, два распущенных ряда и один очень красивый результат.", 22, 86, 9, 3, 1900),
    ("Сколько стоит сумка ручной работы? Отвечаю без маркетинговых сказок.", 50, 201, 44, 9, 5300),
    ("Мой кот помогает вязать. Точнее, контролирует клубок.", 80, 146, 23, 7, 3500),
    ("Наконец-то сфотографировала новую коллекцию. Какая сумка ваша любимая?", 130, 94, 9, 4, 2100),
]


def demo_trend_items(*, now=None) -> list[dict[str, Any]]:
    now = now or utcnow()
    items: list[dict[str, Any]] = []
    for index, raw in enumerate(_RAW_DEMO_POSTS, 1):
        published = now - timedelta(hours=int(raw["hours"]))
        items.append(
            {
                "id": f"demo-{index:03d}",
                "text": raw["text"],
                "permalink": f"https://www.threads.com/@demo/post/DEMO{index:03d}",
                "username": raw["author"],
                "author_name": raw["author"].replace("_", " ").title(),
                "timestamp": published.isoformat() + "Z",
                "media_type": "TEXT_POST",
                "search_rank": index,
                "search_type": "TOP",
                "keyword": raw["keyword"],
                "topic_tag": raw["topic"],
                "likes": raw["likes"],
                "replies": raw["replies"],
                "reposts": raw["reposts"],
                "quotes": raw["quotes"],
                "views": raw["views"],
                "source": "demo",
                "metrics_source": "demo",
            }
        )
    return items


def demo_own_posts(*, now=None) -> list[dict[str, Any]]:
    now = now or utcnow()
    posts = []
    for index, (text, hours, likes, replies, reposts, views) in enumerate(_DEMO_OWN_POSTS, 1):
        published = now - timedelta(hours=hours)
        posts.append(
            {
                "id": f"demo-own-{index}",
                "text": text,
                "permalink": f"https://www.threads.com/@demo_handmade_studio/post/OWN{index}",
                "timestamp": published.isoformat() + "Z",
                "media_type": "TEXT_POST",
                "likes": likes,
                "replies": replies,
                "reposts": reposts,
                "quotes": 0,
                "views": views,
                "source": "demo",
            }
        )
    return posts


def demo_publish(text: str) -> dict[str, Any]:
    import secrets

    suffix = secrets.token_hex(4).upper()
    return {
        "id": f"demo-published-{suffix}",
        "permalink": f"https://www.threads.com/@demo_handmade_studio/post/DEMO{suffix}",
        "source": "demo",
    }
