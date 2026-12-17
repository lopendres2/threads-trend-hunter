"""Application paths, constants and secure secret handling."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

APP_NAME = "Threads Trend Hunter"
APP_SLUG = "threads-trend-hunter"
KEYRING_SERVICE = "com.threads-trend-hunter"

THREADS_GRAPH_URL = "https://graph.threads.com/v1.0"
THREADS_OAUTH_URL = "https://threads.com/oauth/authorize"
THREADS_TOKEN_URL = "https://graph.threads.com/oauth/access_token"
THREADS_LONG_TOKEN_URL = "https://graph.threads.com/access_token"
THREADS_REFRESH_TOKEN_URL = "https://graph.threads.com/refresh_access_token"

DEFAULT_KEYWORDS = [
    "вязание",
    "вязание крючком",
    "вязание спицами",
    "вязаная сумка",
    "handmade",
    "ручная работа",
    "пряжа",
]

DEFAULT_NICHE_KEYWORDS = [
    "вязание",
    "вязаный",
    "крючок",
    "спицы",
    "пряжа",
    "handmade",
    "ручная работа",
    "рукоделие",
    "сумка",
    "шоппер",
    "свитер",
    "кардиган",
    "аксессуары",
]

DEFAULT_SETTINGS: dict[str, object] = {
    "demo_mode": True,
    "threads_user_id": "",
    "threads_username": "",
    "threads_token_expires_at": "",
    "openai_model": "gpt-4o-mini",
    "openai_base_url": "https://api.openai.com/v1",
    "keywords": DEFAULT_KEYWORDS,
    "niche_keywords": DEFAULT_NICHE_KEYWORDS,
    "collect_period_days": 7,
    "collect_search_type": "TOP",
    "collect_limit": 50,
    "parser_interval_minutes": 60,
    "parser_enabled": True,
    "auto_publish_enabled": False,
    "require_manual_approval": True,
    "style_notes": (
        "Тёплый, живой и немного самоироничный тон. Короткие абзацы, "
        "честные детали процесса, без канцелярита и агрессивных продаж."
    ),
    "timezone": "local",
    "last_trend_sync": "",
    "last_account_sync": "",
    "allow_demo_publish": True,
    "onboarding_done": False,
}


def default_data_dir() -> Path:
    override = os.getenv("TTH_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == "win32":
        base = Path(os.getenv("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "threads-trend-hunter"


@dataclass(slots=True)
class AppConfig:
    data_dir: Path = field(default_factory=default_data_dir)
    db_path: Path | None = None
    log_dir: Path | None = None
    backup_dir: Path | None = None

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir).expanduser().resolve()
        self.db_path = Path(self.db_path or self.data_dir / "trend_hunter.db")
        self.log_dir = Path(self.log_dir or self.data_dir / "logs")
        self.backup_dir = Path(self.backup_dir or self.data_dir / "backups")

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.log_dir, self.backup_dir):
            path.mkdir(parents=True, exist_ok=True)

    @property
    def db_url(self) -> str:
        return f"sqlite:///{self.db_path}"

    @property
    def log_file(self) -> Path:
        return self.log_dir / "app.log"


class SecretStoreError(RuntimeError):
    pass


# Values registered here are scrubbed from logs and error text as a last line
# of defence, even when a call site forgot to pass the secret explicitly.
_KNOWN_SECRETS: set[str] = set()
_SECRET_KEYS = frozenset(
    {
        "threads_access_token",
        "threads_refresh_token",
        "threads_app_secret",
        "openai_api_key",
    }
)


def register_secret_value(value: str | None) -> None:
    text = (value or "").strip()
    if len(text) >= 4:
        _KNOWN_SECRETS.add(text)


def known_secret_values() -> tuple[str, ...]:
    return tuple(_KNOWN_SECRETS)


class SecretStore:
    """Store tokens in the operating system keyring, never in SQLite.

    A secret saved for the connected account (memory or keyring) takes
    precedence over an ambient environment variable.  The environment is only
    a fallback for unattended launches and CI, so ``THREADS_ACCESS_TOKEN``
    cannot silently replace the token of a different connected account.
    ``delete()`` removes memory/keyring values only; environment variables are
    never touched by the application.
    """

    ENV_NAMES = {
        "threads_access_token": ("THREADS_ACCESS_TOKEN",),
        "openai_api_key": ("OPENAI_API_KEY", "LLM_API_KEY"),
        "threads_app_secret": ("THREADS_APP_SECRET",),
        "threads_app_id": ("THREADS_APP_ID",),
    }

    def __init__(self, service: str = KEYRING_SERVICE) -> None:
        self.service = service
        self._memory: dict[str, str] = {}
        self.last_write_warning = ""
        self._keyring = None
        try:
            import keyring  # type: ignore
            self._keyring = keyring
        except ImportError:
            self._keyring = None

    def env_value(self, name: str) -> str | None:
        """Return the environment value for a secret, if any."""
        for env_name in self.ENV_NAMES.get(name, ()):
            value = os.getenv(env_name)
            if value and value.strip():
                cleaned = value.strip()
                if name in _SECRET_KEYS:
                    register_secret_value(cleaned)
                return cleaned
        return None

    def _keyring_value(self, name: str) -> str | None:
        if self._keyring is None:
            return None
        try:
            return self._keyring.get_password(self.service, name)
        except Exception:
            return None

    def get(self, name: str) -> str | None:
        # Connected-account secrets (memory, then keyring) win over ENV.
        value: str | None = None
        if name in self._memory and self._memory[name]:
            value = self._memory[name]
        else:
            stored = self._keyring_value(name)
            if stored:
                value = stored
            else:
                value = self.env_value(name)
        if value and name in _SECRET_KEYS:
            register_secret_value(value)
        return value

    def source(self, name: str) -> str:
        """Where the effective secret comes from: memory, keyring, env or ""."""
        if self._memory.get(name):
            return "memory"
        if self._keyring_value(name):
            return "keyring"
        if self.env_value(name):
            return "env"
        return ""

    def env_is_shadowed(self, name: str) -> bool:
        """True when an ENV secret exists but a stored value takes precedence."""
        return self.source(name) in {"memory", "keyring"} and bool(self.env_value(name))

    def set(self, name: str, value: str | None) -> None:
        self.last_write_warning = ""
        value = (value or "").strip()
        if not value:
            self.delete(name)
            return
        if name in _SECRET_KEYS:
            register_secret_value(value)
        if self._keyring is None:
            # Keeping the value in memory is safer than writing it to disk.
            self._memory[name] = value
            self.last_write_warning = (
                "Модуль keyring не установлен. Секрет сохранён только до закрытия "
                "приложения. Установите зависимость keyring или задайте переменную окружения."
            )
            raise SecretStoreError(self.last_write_warning)
        try:
            self._keyring.set_password(self.service, name, value)
            self._memory[name] = value
            self.last_write_warning = ""
        except Exception as exc:  # noqa: BLE001
            self._memory[name] = value
            self.last_write_warning = (
                f"Системное хранилище ключей недоступно ({exc}). "
                "Секрет сохранён только до закрытия приложения."
            )
            raise SecretStoreError(self.last_write_warning) from exc

    def delete(self, name: str) -> None:
        # Only the application-owned copies are removed.  ENV is read-only for
        # the app: disconnect() must never mutate the user's environment.
        self._memory.pop(name, None)
        if self._keyring is not None:
            try:
                self._keyring.delete_password(self.service, name)
            except Exception:
                pass

    @property
    def keyring_available(self) -> bool:
        if self._keyring is None:
            return False
        try:
            backend = self._keyring.get_keyring()
            return backend is not None and "fail" not in backend.__class__.__name__.lower()
        except Exception:
            return False

    def has(self, name: str) -> bool:
        return bool(self.get(name))
