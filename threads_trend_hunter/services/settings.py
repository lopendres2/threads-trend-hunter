"""Typed access to application settings stored in SQLite."""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select

from ..config import DEFAULT_SETTINGS
from ..db import Database
from ..models import AppSetting

log = logging.getLogger("threads_trend_hunter.settings")


class SettingsService:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._cache: dict[str, Any] = {}
        self._loaded = False

    def _load(self) -> None:
        if self._loaded:
            return
        with self.db.session() as session:
            rows = session.scalars(select(AppSetting)).all()
            self._cache = {row.key: row.value for row in rows}
        self._loaded = True

    def get(self, key: str, default: Any = None) -> Any:
        self._load()
        if key in self._cache and self._cache[key] is not None:
            return self._cache[key]
        if key in DEFAULT_SETTINGS:
            return DEFAULT_SETTINGS[key]
        return default

    def get_bool(self, key: str, default: bool = False) -> bool:
        value = self.get(key, default)
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        return str(value).strip().lower() in {"1", "true", "yes", "on", "да"}

    def get_int(self, key: str, default: int = 0) -> int:
        try:
            return int(self.get(key, default))
        except (TypeError, ValueError):
            return default

    def get_list(self, key: str) -> list[str]:
        value = self.get(key, [])
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        if isinstance(value, str):
            return [item.strip() for item in value.splitlines() if item.strip()]
        return []

    def set(self, key: str, value: Any, *, commit: bool = True) -> None:
        self._load()
        self._cache[key] = value
        if not commit:
            return
        with self.db.session() as session:
            row = session.get(AppSetting, key)
            if row is None:
                row = AppSetting(key=key, value=value)
                session.add(row)
            else:
                row.value = value

    def set_many(self, values: dict[str, Any]) -> None:
        self._load()
        self._cache.update(values)
        with self.db.session() as session:
            for key, value in values.items():
                row = session.get(AppSetting, key)
                if row is None:
                    session.add(AppSetting(key=key, value=value))
                else:
                    row.value = value

    def all(self) -> dict[str, Any]:
        self._load()
        result = dict(DEFAULT_SETTINGS)
        result.update(self._cache)
        return result

    def invalidate(self) -> None:
        self._loaded = False
        self._cache.clear()
