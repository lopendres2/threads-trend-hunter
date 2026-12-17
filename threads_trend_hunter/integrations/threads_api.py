"""Client for Meta's official Threads API.

Only documented endpoints are used.  No HTML scraping, CAPTCHA bypassing or
private endpoints are present in this project.
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable

import requests

from ..config import (
    THREADS_GRAPH_URL,
    THREADS_LONG_TOKEN_URL,
    THREADS_OAUTH_URL,
    THREADS_REFRESH_TOKEN_URL,
    THREADS_TOKEN_URL,
    known_secret_values,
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

# Documented retryable transport/server conditions.  Everything else (400, 401,
# 403, 404, ...) is permanent and must never be retried.
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
RATE_LIMIT_ERROR_CODES = frozenset({4, 17, 32, 613})
PERMISSION_ERROR_CODES = frozenset({10, 200})
TOKEN_ERROR_CODES = frozenset({190})

_RATE_LIMIT_USAGE_KEYS = ("call_count", "total_cputime", "total_time")

_SENSITIVE_PARAM_RE = re.compile(
    r"(?i)\b(access_token|refresh_token|client_secret|input_token|code)=([^&\s'\")]+)"
)
_BEARER_RE = re.compile(r"(?i)\b(Bearer)\s+([A-Za-z0-9._~+/=-]+)")
_JSON_SECRET_RE = re.compile(
    r'(?i)("(?:access_token|refresh_token|client_secret|input_token|code)"\s*:\s*")([^"]+)(")'
)


def parse_retry_after(value: Any) -> float | None:
    """Parse a ``Retry-After`` header (seconds or HTTP-date).

    Invalid values are ignored instead of failing the request; the caller then
    falls back to exponential backoff.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            moment = parsedate_to_datetime(text)
        except (TypeError, ValueError, OverflowError):
            return None
        if moment is None:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        seconds = (moment - datetime.now(timezone.utc)).total_seconds()
    if not math.isfinite(seconds):
        return None
    return max(0.0, seconds)


def _json_header(value: Any) -> dict[str, Any] | None:
    if not value:
        return None
    try:
        parsed = json.loads(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _collect_usage(value: Any, target: list[float]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _RATE_LIMIT_USAGE_KEYS:
                try:
                    number = float(item)
                except (TypeError, ValueError):
                    pass
                else:
                    if math.isfinite(number):
                        target.append(number)
            else:
                _collect_usage(item, target)
    elif isinstance(value, list):
        for item in value:
            _collect_usage(item, target)


@dataclass(slots=True)
class RateLimitInfo:
    """Rate-limit headers actually exposed by Meta's Graph/Threads API.

    Only documented headers are read: ``Retry-After``, ``X-App-Usage`` and
    ``X-Business-Use-Case-Usage``.  Nothing is invented when a header is
    missing.
    """

    retry_after: float | None = None
    app_usage: dict[str, Any] | None = None
    business_use_case_usage: dict[str, Any] | None = None

    @property
    def usage_percent(self) -> float | None:
        values: list[float] = []
        _collect_usage(self.app_usage, values)
        _collect_usage(self.business_use_case_usage, values)
        return max(values) if values else None

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.retry_after is not None:
            data["retry_after"] = self.retry_after
        if self.app_usage is not None:
            data["app_usage"] = self.app_usage
        if self.business_use_case_usage is not None:
            data["business_use_case_usage"] = self.business_use_case_usage
        return data



def redact_secrets(text: Any, *secrets: str) -> str:
    """Strip OAuth tokens/codes from free text such as URLs and exceptions.

    Two layers are used: exact values supplied by the caller (defence in depth
    for tokens embedded without a parameter name) and a pattern for the
    documented query parameters.  ``error_code=`` is not matched because the
    leading underscore is a word character, so ``\\bcode=`` cannot start there.
    """
    safe = str(text if text is not None else "")
    for secret in (*known_secret_values(), *secrets):
        if secret and len(secret) >= 4:
            safe = safe.replace(secret, "***")
    safe = _SENSITIVE_PARAM_RE.sub(r"\1=***", safe)
    safe = _BEARER_RE.sub(r"\1 ***", safe)
    return _JSON_SECRET_RE.sub(r"\1***\3", safe)


def _redact_payload(value: Any, secrets: tuple[str, ...]) -> Any:
    """Recursively redact string values inside an API error payload."""
    if isinstance(value, str):
        return redact_secrets(value, *secrets)
    if isinstance(value, dict):
        return {key: _redact_payload(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_payload(item, secrets) for item in value]
    return value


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
        secrets: tuple[str, ...] | list[str] = (),
        retry_after: float | None = None,
        rate_limit: RateLimitInfo | None = None,
        attempts: int = 1,
        network_error: bool = False,
        uncertain: bool = False,
    ) -> None:
        # Central sanitisation: no access/refresh token may survive in the
        # exception message or payload, even if a lower layer echoed the URL.
        safe_secrets = tuple(secret for secret in secrets if secret)
        super().__init__(redact_secrets(message, *safe_secrets))
        self.status_code = status_code
        self.error_code = error_code
        self.error_subcode = error_subcode
        self.payload = _redact_payload(payload or {}, safe_secrets)
        self.retry_after = retry_after
        self.rate_limit = rate_limit or RateLimitInfo(retry_after=retry_after)
        self.attempts = max(1, int(attempts))
        self.network_error = network_error
        self.uncertain = uncertain

    @property
    def is_rate_limited(self) -> bool:
        if self.status_code == 429 or self.error_code in RATE_LIMIT_ERROR_CODES:
            return True
        text = str(self).lower()
        return "rate limit" in text or "too many requests" in text

    @property
    def is_token_error(self) -> bool:
        if self.status_code == 401 or self.error_code in TOKEN_ERROR_CODES:
            return True
        text = str(self).lower()
        return (
            ("access token" in text or "oauth" in text)
            and ("invalid" in text or "expired" in text or "истёк" in text)
        )

    @property
    def is_permission_error(self) -> bool:
        if self.status_code == 403 or self.error_code in PERMISSION_ERROR_CODES:
            return True
        text = str(self).lower()
        return "permission" in text or "scope" in text

    @property
    def is_temporary(self) -> bool:
        return self.network_error or self.status_code in RETRYABLE_STATUS

    @property
    def resume_at(self) -> datetime | None:
        if self.retry_after is None:
            return None
        from ..utils import utcnow

        return utcnow() + timedelta(seconds=self.retry_after)

    @property
    def permission_hint(self) -> str:
        if self.is_token_error:
            return "Токен истёк или отозван. Подключите аккаунт заново."
        if self.is_permission_error:
            return (
                "Проверьте права приложения Meta: threads_basic, "
                "threads_content_publish, threads_manage_insights и "
                "threads_keyword_search (последнее требует App Review)."
            )
        if self.is_rate_limited:
            if self.retry_after is not None:
                wait = max(1, int(round(self.retry_after)))
                return (
                    "Достигнут лимит Threads API. "
                    f"Повторите примерно через {wait} с."
                )
            return "Достигнут лимит Threads API. Подождите и повторите позже."
        if self.is_temporary:
            return "Threads API временно недоступен. Повторите позже."
        return ""


class ThreadsAPIUncertainError(ThreadsAPIError):
    """The server may have applied a non-idempotent request.

    Raised when a POST/DELETE fails after the request could have reached Meta
    (network error, timeout or 5xx).  Callers must not retry automatically;
    the user should verify the result in Threads first.
    """

    def __init__(self, message: str, **kwargs: Any) -> None:
        kwargs["uncertain"] = True
        super().__init__(message, **kwargs)


def describe_api_error(exc: BaseException | str) -> str:
    """Build one safe, actionable user-facing message for an API failure."""
    if isinstance(exc, ThreadsAPIError):
        base = str(exc).strip() or "Ошибка Threads API."
        if exc.uncertain and "Проверьте публикацию" not in base:
            base = (
                f"{base} Результат запроса неизвестен. "
                "Проверьте публикацию в Threads перед повтором."
            )
        hint = exc.permission_hint
        if hint and hint not in base:
            base = f"{base} {hint}"
        return base.strip()
    return str(exc).strip()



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
        max_retries: int = 3,
        retry_base_delay: float = 0.5,
        retry_max_delay: float = 8.0,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.access_token = access_token
        self.user_id = user_id or "me"
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.http = session or requests.Session()
        self.max_retries = max(0, int(max_retries))
        self.retry_base_delay = max(0.0, float(retry_base_delay))
        self.retry_max_delay = max(self.retry_base_delay, float(retry_max_delay))
        self._sleep = sleep or time.sleep

    # ------------------------------------------------------------------ HTTP
    def _backoff_delay(self, attempt: int) -> float:
        """Exponential backoff for the retry that follows ``attempt``."""
        delay = self.retry_base_delay * (2 ** max(0, attempt - 1))
        return min(self.retry_max_delay, delay)

    @staticmethod
    def _rate_limit_info(response: Any) -> RateLimitInfo:
        headers = getattr(response, "headers", None) or {}
        retry_after = parse_retry_after(
            headers.get("Retry-After") or headers.get("retry-after")
        )
        app_usage = _json_header(
            headers.get("X-App-Usage") or headers.get("x-app-usage")
        )
        business = _json_header(
            headers.get("X-Business-Use-Case-Usage")
            or headers.get("x-business-use-case-usage")
        )
        return RateLimitInfo(
            retry_after=retry_after,
            app_usage=app_usage,
            business_use_case_usage=business,
        )

    @staticmethod
    def _response_payload(response: Any) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        return payload if isinstance(payload, dict) else {}

    def _network_error(
        self,
        exc: requests.RequestException,
        *,
        method: str,
        attempt: int,
        uncertain: bool,
    ) -> ThreadsAPIError:
        detail = f"Сетевая ошибка Threads API ({type(exc).__name__}): {exc}"
        if attempt > 1:
            detail += f" (попыток: {attempt})"
        error_cls = ThreadsAPIUncertainError if uncertain else ThreadsAPIError
        return error_cls(
            detail,
            secrets=(self.access_token,),
            attempts=attempt,
            network_error=True,
        )

    def _http_error(
        self,
        *,
        status: int,
        error: dict[str, Any],
        payload: dict[str, Any],
        message: str,
        rate_limit: RateLimitInfo,
        attempt: int,
        uncertain: bool,
    ) -> ThreadsAPIError:
        error_cls = ThreadsAPIUncertainError if uncertain else ThreadsAPIError
        return error_cls(
            f"Threads API: {message}",
            status_code=status,
            error_code=error.get("code") or payload.get("code"),
            error_subcode=error.get("error_subcode"),
            payload=payload,
            secrets=(self.access_token,),
            retry_after=rate_limit.retry_after,
            rate_limit=rate_limit,
            attempts=attempt,
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        retry_policy: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Perform one API request with bounded, safe retries.

        GET/HEAD are idempotent and retried on 429/5xx and transient network
        errors.  POST/DELETE default to a single attempt: after an ambiguous
        network result they raise ``ThreadsAPIUncertainError`` instead of
        risking duplicate side effects.  ``retry_policy="rate_limit"`` is the
        explicit opt-in for POST operations that are safe to retry only when
        Meta answered 429 (the request was definitely rejected).
        """
        url = path if path.startswith("http") else f"{self.base_url}/{path.lstrip('/')}"
        safe_path = redact_secrets(path, self.access_token)
        params = dict(kwargs.pop("params", {}) or {})
        data = kwargs.pop("data", {}) or {}
        headers = dict(kwargs.pop("headers", {}) or {})
        # Keep the access token out of the URL/query string.  Meta's Graph and
        # Threads APIs accept it in the Authorization header.
        headers.setdefault("Authorization", f"Bearer {self.access_token}")
        method = method.upper()
        policy = retry_policy or (
            "idempotent" if method in {"GET", "HEAD"} else "none"
        )
        max_attempts = self.max_retries + 1 if policy != "none" else 1
        attempt = 0
        while True:
            attempt += 1
            try:
                response = self.http.request(
                    method,
                    url,
                    params=params,
                    data=data,
                    headers=headers,
                    timeout=self.timeout,
                    **kwargs,
                )
            except (requests.ConnectionError, requests.Timeout) as exc:
                if policy == "idempotent" and attempt < max_attempts:
                    delay = self._backoff_delay(attempt)
                    log.warning(
                        "Threads API %s %s: %s, повтор %d/%d через %.2f с",
                        method,
                        safe_path,
                        type(exc).__name__,
                        attempt,
                        self.max_retries,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                raise self._network_error(
                    exc,
                    method=method,
                    attempt=attempt,
                    uncertain=policy != "idempotent",
                ) from None
            except requests.RequestException as exc:
                # Any other transport error on a non-idempotent request is
                # ambiguous too: Meta may already have applied the side effect.
                raise self._network_error(
                    exc,
                    method=method,
                    attempt=attempt,
                    uncertain=policy != "idempotent",
                ) from None

            status = int(getattr(response, "status_code", 0) or 0)
            payload = self._response_payload(response)
            if status >= 400 or "error" in payload:
                rate_limit = self._rate_limit_info(response)
                error = (
                    payload.get("error", payload)
                    if isinstance(payload, dict)
                    else {}
                )
                if not isinstance(error, dict):
                    error = {}
                message = (
                    error.get("message")
                    or payload.get("error_message")
                    or f"HTTP {status}"
                )
                retry_allowed = (
                    status in RETRYABLE_STATUS
                    and policy != "none"
                    and attempt < max_attempts
                    and (policy != "rate_limit" or status == 429)
                )
                retry_after = rate_limit.retry_after
                if retry_allowed and (
                    retry_after is None or retry_after <= self.retry_max_delay
                ):
                    delay = (
                        retry_after
                        if retry_after is not None
                        else self._backoff_delay(attempt)
                    )
                    delay = max(0.0, min(delay, self.retry_max_delay))
                    log.warning(
                        "Threads API %s %s: HTTP %d, повтор %d/%d через %.2f с",
                        method,
                        safe_path,
                        status,
                        attempt,
                        self.max_retries,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                uncertain = (
                    policy != "idempotent"
                    and status in {500, 502, 503, 504}
                )
                raise self._http_error(
                    status=status,
                    error=error,
                    payload=payload,
                    message=str(message),
                    rate_limit=rate_limit,
                    attempt=attempt,
                    uncertain=uncertain,
                )
            return payload

    def _get(self, path: str, **params: Any) -> dict[str, Any]:
        return self._request("GET", path, params=params)

    def _post(
        self, path: str, *, retry_policy: str = "none", **data: Any
    ) -> dict[str, Any]:
        return self._request("POST", path, retry_policy=retry_policy, data=data)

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
        # Creating a container is a POST, but a 429 answer means Meta rejected
        # it before doing any work, so retrying only that status is safe.
        payload = self._post(
            f"{self.user_id}/threads", retry_policy="rate_limit", **data
        )
        container_id = str(payload.get("id") or "")
        if not container_id:
            raise ThreadsAPIUncertainError(
                "Threads API не вернул id контейнера публикации. "
                "Результат создания контейнера неизвестен.",
                secrets=(self.access_token,),
            )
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
                    payload.get("error_message") or f"Контейнер публикации: {status}",
                    secrets=(self.access_token,),
                )
            time.sleep(delay)
        raise ThreadsAPIError(
            f"Контейнер публикации не готов (статус: {status or 'неизвестен'}). "
            "Публикация не отправлена.",
            secrets=(self.access_token,),
        )

    def publish_container(self, container_id: str) -> str:
        # Never retried: an ambiguous network/5xx result may already have
        # created the post, and a retry would duplicate it.
        payload = self._post(
            f"{self.user_id}/threads_publish", creation_id=container_id
        )
        media_id = str(payload.get("id") or "")
        if not media_id:
            raise ThreadsAPIUncertainError(
                "Threads API не вернул id опубликованного поста. "
                "Проверьте публикацию в Threads.",
                secrets=(self.access_token,),
            )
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
            status = self.wait_for_container(
                container_id, attempts=wait_attempts, delay=1.5
            )
            if status not in {"FINISHED", "PUBLISHED"}:
                raise ThreadsAPIError(
                    f"Контейнер публикации не готов (статус: {status or 'неизвестен'}). "
                    "Публикация не отправлена.",
                    secrets=(self.access_token,),
                )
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
            raise ThreadsAPIError(
                f"Не удалось обменять код авторизации ({type(exc).__name__}): {exc}",
                secrets=(code, client_secret),
            ) from None
        if response.status_code >= 400 or "access_token" not in payload:
            raise ThreadsAPIError(
                payload.get("error_message") or "Meta отклонила код авторизации.",
                status_code=response.status_code,
                payload=payload,
                secrets=(code, client_secret),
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
            # Secrets stay in the HTTPS POST body instead of the URL query
            # string, so proxies and transport errors never expose them.
            response = http.post(
                THREADS_LONG_TOKEN_URL,
                data={
                    "grant_type": "th_exchange_token",
                    "client_secret": app_secret,
                    "access_token": short_lived_token,
                },
                timeout=30,
            )
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise ThreadsAPIError(
                f"Не удалось получить долгоживущий токен ({type(exc).__name__}): {exc}",
                secrets=(short_lived_token, app_secret),
            ) from None
        if response.status_code >= 400 or "access_token" not in payload:
            raise ThreadsAPIError(
                payload.get("error_message") or "Meta не выдала долгоживущий токен.",
                status_code=response.status_code,
                payload=payload,
                secrets=(short_lived_token, app_secret),
            )
        return payload

    @staticmethod
    def refresh_long_lived(
        long_lived_token: str, *, session: requests.Session | None = None
    ) -> dict[str, Any]:
        http = session or requests.Session()
        try:
            response = http.post(
                THREADS_REFRESH_TOKEN_URL,
                data={
                    "grant_type": "th_refresh_token",
                    "access_token": long_lived_token,
                },
                timeout=30,
            )
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise ThreadsAPIError(
                f"Не удалось обновить токен ({type(exc).__name__}): {exc}",
                secrets=(long_lived_token,),
            ) from None
        if response.status_code >= 400 or "access_token" not in payload:
            raise ThreadsAPIError(
                payload.get("error_message") or "Meta отклонила обновление токена.",
                status_code=response.status_code,
                payload=payload,
                secrets=(long_lived_token,),
            )
        return payload

    @staticmethod
    def debug_token(
        token: str,
        app_access_token: str | None = None,
        *,
        session: requests.Session | None = None,
    ) -> dict[str, Any]:
        """Optional token inspection via the Graph debug endpoint.

        Threads currently exposes a dedicated ``/debug_token`` reference but
        not all app types can call it; the UI treats this as best effort.
        Both tokens are sent in headers/body rather than the URL query.
        """
        http = session or requests.Session()
        auth_token = app_access_token or token
        try:
            response = http.post(
                f"{THREADS_GRAPH_URL}/debug_token",
                headers={"Authorization": f"Bearer {auth_token}"},
                data={"input_token": token},
                timeout=20,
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
