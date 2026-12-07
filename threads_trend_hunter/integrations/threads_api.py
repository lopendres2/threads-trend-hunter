"""Client for Meta's official Threads API.

Only documented endpoints are used.  No HTML scraping, CAPTCHA bypassing or
private endpoints are present in this project.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

import requests

from ..config import (
    THREADS_GRAPH_URL,
    THREADS_LONG_TOKEN_URL,
    THREADS_OAUTH_URL,
    THREADS_REFRESH_TOKEN_URL,
    THREADS_TOKEN_URL,
)
from ..utils import parse_datetime

log = logging.getLogger("threads_trend_hunter.threads_api")

POST_FIELDS = (
    "id,media_product_type,media_type,media_url,permalink,username,text,"
    "topic_tag,timestamp,shortcode,thumbnail_url,children,is_quote_post,"
    "is_reply,has_replies,link_attachment_url,is_verified,profile_picture_url"
)

SEARCH_FIELDS = (
    "id,text,media_type,permalink,timestamp,username,has_replies,"
    "is_quote_post,is_reply"
)

MEDIA_INSIGHTS = ("views", "likes", "replies", "reposts", "quotes", "shares")
USER_INSIGHTS = ("views", "likes", "replies", "reposts", "quotes", "clicks", "followers_count")


def _utc_epoch(value: datetime) -> int:
    """Convert a stored naive-UTC or aware datetime to a UTC Unix timestamp."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return int(value.timestamp())


class ThreadsAPIError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: int | None = None,
        error_subcode: int | None = None,
        payload: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.error_subcode = error_subcode
        self.payload = payload or {}

    @property
    def permission_hint(self) -> str:
        text = str(self).lower()
        if "permission" in text or "scope" in text or self.error_code in {10, 200}:
            return (
                "Проверьте права приложения Meta: threads_basic, "
                "threads_content_publish, threads_manage_insights и "
                "threads_keyword_search (последнее требует App Review)."
            )
        if "rate" in text or self.error_code in {4, 17, 32, 613}:
            return "Достигнут лимит Threads API. Подождите и повторите позже."
        if "token" in text or self.error_code == 190:
            return "Токен истёк или отозван. Подключите аккаунт заново."
        return ""


@dataclass(slots=True)
class PublishResult:
    media_id: str
    permalink: str = ""
    raw: dict | None = None


class ThreadsAPI:
    def __init__(
        self,
        access_token: str,
        user_id: str = "me",
        *,
        base_url: str = THREADS_GRAPH_URL,
        timeout: int = 30,
        session: requests.Session | None = None,
    ) -> None:
        self.access_token = access_token
        self.user_id = user_id or "me"
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.http = session or requests.Session()

    # ------------------------------------------------------------------ HTTP
    def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        url = path if path.startswith("http") else f"{self.base_url}/{path.lstrip('/')}"
        params = kwargs.pop("params", {}) or {}
        data = kwargs.pop("data", {}) or {}
        params["access_token"] = self.access_token
        try:
            response = self.http.request(
                method, url, params=params, data=data, timeout=self.timeout, **kwargs
            )
        except requests.RequestException as exc:
            raise ThreadsAPIError(f"Сетевая ошибка Threads API: {exc}") from exc

        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if response.status_code >= 400 or "error" in payload:
            error = payload.get("error", payload) if isinstance(payload, dict) else {}
            message = (
                error.get("message")
                or payload.get("error_message")
                or f"HTTP {response.status_code}"
            )
            raise ThreadsAPIError(
                f"Threads API: {message}",
                status_code=response.status_code,
                error_code=error.get("code") or payload.get("code"),
                error_subcode=error.get("error_subcode"),
                payload=payload,
            )
        return payload

    def _get(self, path: str, **params: Any) -> dict[str, Any]:
        return self._request("GET", path, params=params)

    def _post(self, path: str, **data: Any) -> dict[str, Any]:
        return self._request("POST", path, data=data)

    # --------------------------------------------------------------- profile
    def get_me(self) -> dict[str, Any]:
        return self._get(
            "me",
            fields=(
                "id,username,name,threads_profile_picture_url,threads_biography,"
                "is_verified"
            ),
        )

    def get_profile(self, user_id: str | None = None) -> dict[str, Any]:
        return self._get(
            user_id or self.user_id,
            fields=(
                "id,username,name,threads_profile_picture_url,threads_biography,"
                "is_verified"
            ),
        )

    def user_insights(self, metrics: tuple[str, ...] = ("followers_count",)) -> dict[str, Any]:
        return self._get(
            f"{self.user_id}/threads_insights", metric=",".join(metrics)
        )

    def publishing_limit(self) -> dict[str, Any]:
        return self._get(
            f"{self.user_id}/threads_publishing_limit",
            fields="quota_usage,config,reply_quota_usage,reply_config",
        )

    # ----------------------------------------------------------------- posts
    def list_own_posts(
        self,
        *,
        limit: int = 50,
        since: datetime | None = None,
        until: datetime | None = None,
        after: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"fields": POST_FIELDS, "limit": max(1, min(limit, 100))}
        if since:
            params["since"] = _utc_epoch(since)
        if until:
            params["until"] = _utc_epoch(until)
        if after:
            params["after"] = after
        return self._get(f"{self.user_id}/threads", **params)

    def get_own_posts(self, limit: int = 50, since: datetime | None = None) -> list[dict[str, Any]]:
        """Fetch up to ``limit`` posts, following documented cursor paging."""
        posts: list[dict[str, Any]] = []
        after: str | None = None
        while len(posts) < limit:
            page = self.list_own_posts(limit=min(100, limit - len(posts)), since=since, after=after)
            posts.extend(page.get("data", []))
            after = (page.get("paging") or {}).get("cursors", {}).get("after")
            if not after or not page.get("data"):
                break
        return posts[:limit]

    def media_insights(self, media_id: str) -> dict[str, Any]:
        return self._get(
            f"{media_id}/insights", metric=",".join(MEDIA_INSIGHTS)
        )

    @staticmethod
    def parse_insights(payload: dict[str, Any]) -> dict[str, int]:
        values: dict[str, int] = {}
        for item in payload.get("data", []) or []:
            name = item.get("name")
            if not name:
                continue
            if "total_value" in item:
                value = (item.get("total_value") or {}).get("value")
            else:
                points = item.get("values") or []
                value = points[-1].get("value") if points else None
            if value is not None:
                try:
                    values[name] = int(value)
                except (TypeError, ValueError):
                    pass
        return values

    # ---------------------------------------------------------------- search
    def keyword_search(
        self,
        query: str,
        *,
        search_type: str = "TOP",
        search_mode: str = "KEYWORD",
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "q": query,
            "search_type": search_type,
            "search_mode": search_mode,
            "fields": SEARCH_FIELDS,
            "limit": max(1, min(limit, 100)),
        }
        if since:
            params["since"] = _utc_epoch(since)
        if until:
            params["until"] = _utc_epoch(until)
        return self._get("keyword_search", **params)

    def search_posts(
        self,
        query: str,
        *,
        search_type: str = "TOP",
        search_mode: str = "KEYWORD",
        since: datetime | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        payload = self.keyword_search(
            query,
            search_type=search_type,
            search_mode=search_mode,
            since=since,
            limit=limit,
        )
        return payload.get("data", []) or []

    # -------------------------------------------------------------- publish
    def create_text_container(self, text: str, *, topic_tag: str | None = None) -> str:
        data: dict[str, Any] = {"media_type": "TEXT", "text": text}
        if topic_tag:
            data["topic_tag"] = topic_tag
        payload = self._post(f"{self.user_id}/threads", **data)
        container_id = str(payload.get("id") or "")
        if not container_id:
            raise ThreadsAPIError("Threads API не вернул id контейнера публикации.")
        return container_id

    def wait_for_container(self, container_id: str, *, attempts: int = 10, delay: float = 2.0) -> str:
        status = "IN_PROGRESS"
        for _ in range(attempts):
            payload = self._get(container_id, fields="status,error_message")
            status = str(payload.get("status") or "").upper()
            if status in {"FINISHED", "PUBLISHED"}:
                return status
            if status in {"ERROR", "EXPIRED"}:
                raise ThreadsAPIError(
                    payload.get("error_message") or f"Контейнер публикации: {status}"
                )
            time.sleep(delay)
        return status

    def publish_container(self, container_id: str) -> str:
        payload = self._post(
            f"{self.user_id}/threads_publish", creation_id=container_id
        )
        media_id = str(payload.get("id") or "")
        if not media_id:
            raise ThreadsAPIError("Threads API не вернул id опубликованного поста.")
        return media_id

    def publish_text(
        self,
        text: str,
        *,
        topic_tag: str | None = None,
        wait_for_ready: bool = True,
        wait_attempts: int = 8,
    ) -> PublishResult:
        container_id = self.create_text_container(text, topic_tag=topic_tag)
        if wait_for_ready:
            try:
                self.wait_for_container(container_id, attempts=wait_attempts, delay=1.5)
            except ThreadsAPIError:
                raise
        media_id = self.publish_container(container_id)
        permalink = ""
        try:
            media = self._get(media_id, fields="permalink")
            permalink = media.get("permalink", "")
        except ThreadsAPIError:
            pass
        return PublishResult(media_id=media_id, permalink=permalink)

    def delete_post(self, media_id: str) -> bool:
        payload = self._request("DELETE", media_id)
        return bool(payload.get("success", True))

    # ----------------------------------------------------------------- token
    @staticmethod
    def build_authorize_url(
        client_id: str,
        redirect_uri: str,
        scopes: list[str],
        state: str,
    ) -> str:
        from urllib.parse import urlencode

        query = urlencode(
            {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "scope": ",".join(scopes),
                "response_type": "code",
                "state": state,
            }
        )
        return f"{THREADS_OAUTH_URL}?{query}"

    @staticmethod
    def exchange_code(
        code: str,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        *,
        session: requests.Session | None = None,
    ) -> dict[str, Any]:
        http = session or requests.Session()
        try:
            response = http.post(
                THREADS_TOKEN_URL,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "grant_type": "authorization_code",
                    "redirect_uri": redirect_uri,
                    "code": code,
                },
                timeout=30,
            )
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise ThreadsAPIError(f"Не удалось обменять код авторизации: {exc}") from exc
        if response.status_code >= 400 or "access_token" not in payload:
            raise ThreadsAPIError(
                payload.get("error_message") or "Meta отклонила код авторизации.",
                status_code=response.status_code,
                payload=payload,
            )
        return payload

    @staticmethod
    def exchange_long_lived(
        short_lived_token: str,
        app_secret: str,
        *,
        session: requests.Session | None = None,
    ) -> dict[str, Any]:
        http = session or requests.Session()
        try:
            response = http.get(
                THREADS_LONG_TOKEN_URL,
                params={
                    "grant_type": "th_exchange_token",
                    "client_secret": app_secret,
                    "access_token": short_lived_token,
                },
                timeout=30,
            )
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise ThreadsAPIError(f"Не удалось получить долгоживущий токен: {exc}") from exc
        if response.status_code >= 400 or "access_token" not in payload:
            raise ThreadsAPIError(
                payload.get("error_message") or "Meta не выдала долгоживущий токен.",
                status_code=response.status_code,
                payload=payload,
            )
        return payload

    @staticmethod
    def refresh_long_lived(
        long_lived_token: str, *, session: requests.Session | None = None
    ) -> dict[str, Any]:
        http = session or requests.Session()
        try:
            response = http.get(
                THREADS_REFRESH_TOKEN_URL,
                params={
                    "grant_type": "th_refresh_token",
                    "access_token": long_lived_token,
                },
                timeout=30,
            )
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise ThreadsAPIError(f"Не удалось обновить токен: {exc}") from exc
        if response.status_code >= 400 or "access_token" not in payload:
            raise ThreadsAPIError(
                payload.get("error_message") or "Meta отклонила обновление токена.",
                status_code=response.status_code,
                payload=payload,
            )
        return payload

    @staticmethod
    def debug_token(token: str, app_access_token: str | None = None) -> dict[str, Any]:
        """Optional token inspection via the Graph debug endpoint.

        Threads currently exposes a dedicated ``/debug_token`` reference but
        not all app types can call it; the UI treats this as best effort.
        """
        params = {"input_token": token}
        if app_access_token:
            params["access_token"] = app_access_token
        else:
            params["access_token"] = token
        try:
            response = requests.get(
                f"{THREADS_GRAPH_URL}/debug_token", params=params, timeout=20
            )
            return response.json()
        except (requests.RequestException, ValueError):
            return {}


def expiration_from_payload(payload: dict[str, Any]) -> datetime | None:
    expires_in = payload.get("expires_in")
    if not expires_in:
        return None
    from datetime import timedelta

    from ..utils import utcnow

    try:
        return utcnow() + timedelta(seconds=int(expires_in))
    except (TypeError, ValueError):
        return None


def parse_post_timestamp(post: dict[str, Any]) -> datetime | None:
    return parse_datetime(post.get("timestamp") or post.get("published_at"))
