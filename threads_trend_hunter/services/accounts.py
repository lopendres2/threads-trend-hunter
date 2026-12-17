"""Account connection, profile sync and own-post statistics."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from ..config import SecretStore
from ..db import Database
from ..integrations.demo import DEMO_PROFILE, demo_own_posts
from ..integrations.threads_api import (
    ThreadsAPI,
    ThreadsAPIError,
    describe_api_error,
    expiration_from_payload,
    redact_secrets,
)
from ..models import Account, AccountAnalysis, OwnPost, SyncRun
from ..utils import as_utc, parse_datetime, utcnow
from .ai import AIService
from .rate_limits import note_rate_limit
from .scoring import classify_format, classify_topic
from .settings import SettingsService

log = logging.getLogger("threads_trend_hunter.accounts")

# Refresh a long-lived token once less than this much lifetime remains.  The
# scheduler runs every 24 hours, so one daily check always lands inside the
# window before an expiring token is used.
TOKEN_REFRESH_MARGIN_HOURS = 24


class AccountService:
    def __init__(self, db: Database, settings: SettingsService, secrets: SecretStore) -> None:
        self.db = db
        self.settings = settings
        self.secrets = secrets
        self.last_secret_warning = ""
        self._refresh_lock = threading.Lock()

    # ------------------------------------------------------------------ read
    def active_account(self) -> Account | None:
        with self.db.session() as session:
            if self.settings.get_bool("demo_mode", True):
                return session.scalar(
                    select(Account).where(
                        Account.threads_user_id == DEMO_PROFILE["id"],
                        Account.is_active.is_(True),
                    )
                )
            return session.scalar(
                select(Account)
                .where(Account.is_active.is_(True), Account.threads_user_id != DEMO_PROFILE["id"])
                .order_by(Account.updated_at.desc())
            )

    def has_token(self) -> bool:
        """True when an access token is available, regardless of its expiry."""
        return bool(self.secrets.get("threads_access_token"))

    def _active_real_account(self) -> Account | None:
        """Active real account (the one the single stored token belongs to)."""
        with self.db.session() as session:
            account = session.scalar(
                select(Account)
                .where(
                    Account.is_active.is_(True),
                    Account.threads_user_id != DEMO_PROFILE["id"],
                )
                .order_by(Account.updated_at.desc())
            )
            if account is not None:
                session.expunge(account)
            return account

    def token_expiry(self, account: Account | None = None) -> datetime | None:
        """Effective token expiry, with ``Account`` as the primary source.

        The legacy ``threads_token_expires_at`` setting is only a read
        fallback for accounts connected before Stage 6.5.  Whenever a new
        expiry is known it is written to ``Account.token_expires_at`` and the
        setting is kept as a mirror for older builds.
        """
        candidate = account if account is not None else self._active_real_account()
        if candidate is not None and candidate.token_expires_at:
            return as_utc(candidate.token_expires_at)
        return parse_datetime(self.settings.get("threads_token_expires_at"))

    def token_is_expired(
        self, *, now: datetime | None = None, account: Account | None = None
    ) -> bool:
        expiry = self.token_expiry(account)
        if expiry is None:
            return False
        return expiry <= as_utc(now or utcnow())

    def has_api_access(self) -> bool:
        """Token exists and is not known to be expired."""
        return self.has_token() and not self.token_is_expired()

    def _require_real_sync_access(self) -> None:
        """Fail closed instead of silently falling back to demo data.

        A real account may be selected even when its token is missing or has
        expired.  Returning demo data in that situation makes the UI look
        successful and can mislead the user; raise a clear, safe error instead.
        """
        if not self.has_token():
            raise ThreadsAPIError(
                "Синхронизация реального аккаунта недоступна: токен Threads "
                "не подключён. Подключите аккаунт в настройках."
            )
        if self.token_is_expired():
            raise ThreadsAPIError(
                "Синхронизация реального аккаунта недоступна: срок действия "
                "токена Threads истёк. Обновите токен в настройках."
            )

    def needs_token_refresh(
        self,
        *,
        margin_hours: int = TOKEN_REFRESH_MARGIN_HOURS,
        now: datetime | None = None,
    ) -> bool:
        """True when the token expires soon, has expired or has no known expiry."""
        if not self.has_token():
            return False
        expiry = self.token_expiry()
        if expiry is None:
            # Unknown lifetime: keep the token alive on the daily schedule.
            return True
        reference = as_utc(now or utcnow())
        return expiry <= reference + timedelta(hours=max(0, margin_hours))

    def resolve_publication_account(
        self, account_id: int | None, *, real: bool
    ) -> Account:
        """Return the account a publication is bound to, or fail closed.

        The application stores a single Threads access token, so it can only
        publish as the account that token belongs to.  A publication is allowed
        only when it is bound to that account: a missing binding, a deleted
        account, a disconnected account or a different active account all block
        sending.  There is deliberately no fallback to ``active_account()``.
        """
        if account_id is None:
            raise ThreadsAPIError(
                "Публикация не привязана к аккаунту Threads. Отправка запрещена."
            )
        with self.db.session() as session:
            account = session.get(Account, account_id)
            if account is None:
                raise ThreadsAPIError(
                    "Аккаунт публикации больше не существует. Отправка запрещена."
                )
            if real:
                if not account.is_active:
                    raise ThreadsAPIError(
                        "Аккаунт публикации отключён. Отправка запрещена."
                    )
                if not self.has_token():
                    raise ThreadsAPIError(
                        "Threads не подключён. Отправка запрещена."
                    )
                if self.token_is_expired():
                    raise ThreadsAPIError(
                        "Срок действия токена Threads истёк. "
                        "Обновите токен в настройках; отправка запрещена."
                    )
                active = self.active_account()
                if active is None or active.id != account.id:
                    raise ThreadsAPIError(
                        "Публикация привязана к другому аккаунту Threads. "
                        "Отправка запрещена, чтобы не опубликовать пост от чужого имени."
                    )
            session.expunge(account)
            return account

    def api(self) -> ThreadsAPI:
        token = self.secrets.get("threads_access_token")
        if not token:
            raise ThreadsAPIError("Токен Threads не задан. Подключите аккаунт в настройках.")
        if self.token_is_expired():
            raise ThreadsAPIError(
                "Срок действия токена Threads истёк. Обновите токен в настройках."
            )
        account = self.active_account()
        user_id = account.threads_user_id if account else "me"
        return ThreadsAPI(token, user_id or "me")

    def _safe_error(self, exc: BaseException | str, *, token: str | None = None) -> str:
        """Return an actionable error string with the token redacted."""
        if token is None:
            token = self.secrets.get("threads_access_token") or ""
        return redact_secrets(describe_api_error(exc), token)

    def latest_analysis(self, account_id: int | None = None) -> AccountAnalysis | None:
        with self.db.session() as session:
            query = select(AccountAnalysis)
            if account_id is not None:
                query = query.where(AccountAnalysis.account_id == account_id)
            return session.scalars(
                query.order_by(AccountAnalysis.created_at.desc()).limit(1)
            ).first()

    def suggest_search_queries(
        self, ai: AIService, *, limit: int = 10
    ) -> dict[str, Any]:
        """Suggest search queries from the active account without changing settings."""
        active = self.active_account()
        profile: dict[str, Any] = {}
        posts: list[OwnPost] = []
        analysis: AccountAnalysis | None = None
        if active is not None:
            with self.db.session() as session:
                account = session.get(Account, active.id)
                if account is not None:
                    profile = {
                        "id": account.threads_user_id,
                        "username": account.username,
                        "name": account.name,
                        "threads_biography": account.biography,
                        "followers_count": account.followers_count,
                    }
                    posts = list(
                        session.scalars(
                            select(OwnPost)
                            .where(OwnPost.account_id == account.id)
                            .order_by(OwnPost.published_at.desc())
                            .limit(40)
                        ).all()
                    )
                    analysis = session.scalars(
                        select(AccountAnalysis)
                        .where(AccountAnalysis.account_id == account.id)
                        .order_by(AccountAnalysis.created_at.desc())
                        .limit(1)
                    ).first()
                    for item in posts:
                        session.expunge(item)
                    if analysis is not None:
                        session.expunge(analysis)
        return ai.suggest_search_queries(profile, posts, analysis, limit=limit)

    # ------------------------------------------------------------------ demo
    def ensure_demo_account(self) -> Account:
        with self.db.session() as session:
            account = session.scalar(
                select(Account).where(Account.threads_user_id == DEMO_PROFILE["id"])
            )
            if account is None:
                account = Account(
                    threads_user_id=DEMO_PROFILE["id"],
                    username=DEMO_PROFILE["username"],
                    name=DEMO_PROFILE["name"],
                    biography=DEMO_PROFILE["threads_biography"],
                    followers_count=DEMO_PROFILE["followers_count"],
                    is_active=True,
                )
                session.add(account)
                session.flush()
                self._sync_demo_posts(session, account)
            else:
                account.is_active = True
                if not account.own_posts:
                    self._sync_demo_posts(session, account)
            return account

    def _sync_demo_posts(self, session, account: Account) -> None:
        now = utcnow()
        for item in demo_own_posts(now=now):
            post = session.scalar(
                select(OwnPost).where(
                    OwnPost.account_id == account.id, OwnPost.external_id == item["id"]
                )
            )
            if post is None:
                post = OwnPost(account_id=account.id, external_id=item["id"])
                session.add(post)
            post.text = item["text"]
            post.permalink = item["permalink"]
            post.published_at = parse_datetime(item["timestamp"])
            post.likes = item["likes"]
            post.replies = item["replies"]
            post.reposts = item["reposts"]
            post.quotes = item["quotes"]
            post.views = item["views"]
            post.topic = classify_topic(post.text)
            post.format = classify_format(post.text)
            post.last_synced_at = now
            post.raw_json = item
        account.updated_at = now

    # -------------------------------------------------------------- connect
    def connect_with_token(
        self, token: str, *, expires_at: datetime | None = None
    ) -> Account:
        token = (token or "").strip()
        if not token:
            raise ThreadsAPIError("Вставьте access token Threads.")
        expires = as_utc(expires_at)
        api = ThreadsAPI(token, "me")
        profile = api.get_me()
        followers = None
        try:
            insights = api.user_insights(("followers_count",))
            values = ThreadsAPI.parse_insights(insights)
            followers = values.get("followers_count")
        except ThreadsAPIError as exc:
            log.info("Не удалось получить followers_count: %s", self._safe_error(exc, token=token))
        user_id = str(profile.get("id") or "")
        if not user_id:
            raise ThreadsAPIError("Meta не вернула id пользователя.")
        same_account = str(self.settings.get("threads_user_id") or "") == user_id
        with self.db.session() as session:
            account = session.scalar(
                select(Account).where(Account.threads_user_id == user_id)
            )
            if account is None:
                account = Account(threads_user_id=user_id)
                session.add(account)
            account.username = str(profile.get("username") or "")
            account.name = str(profile.get("name") or "")
            account.biography = str(profile.get("threads_biography") or "")
            account.profile_picture_url = str(profile.get("threads_profile_picture_url") or "")
            account.is_verified = bool(profile.get("is_verified"))
            if followers is not None:
                account.followers_count = followers
            # TOKEN-2: Account.token_expires_at is the primary source.  An
            # unknown expiry from a manual token must never erase a known one;
            # the legacy setting is adopted only for the same account.
            if expires is not None:
                account.token_expires_at = expires
            elif account.token_expires_at is None and same_account:
                legacy_expiry = parse_datetime(
                    self.settings.get("threads_token_expires_at")
                )
                if legacy_expiry is not None:
                    account.token_expires_at = legacy_expiry
            account.is_active = True
            account.updated_at = utcnow()
            # OAUTH-3: exactly one real account may be active, because the app
            # keeps a single Threads access token.  The demo account is never
            # touched: it is virtual and is used only in demo mode.
            for other in session.scalars(
                select(Account).where(Account.threads_user_id != user_id)
            ).all():
                if other.threads_user_id != DEMO_PROFILE["id"]:
                    other.is_active = False
        self.last_secret_warning = ""
        try:
            self.secrets.set("threads_access_token", token)
        except Exception as exc:
            # SecretStore saves in memory as a last resort; keep the connection
            # usable for this session, but make the lost persistence explicit.
            self.last_secret_warning = str(exc) or (
                "Токен сохранён только до закрытия приложения."
            )
            log.warning("Токен сохранён только в памяти: %s", self._safe_error(exc, token=token))
        self.settings.set_many(
            {
                "demo_mode": False,
                "threads_user_id": user_id,
                "threads_username": account.username,
                "threads_token_expires_at": (
                    account.token_expires_at.isoformat()
                    if account.token_expires_at
                    else ""
                ),
                "onboarding_done": True,
            }
        )
        log.info("Подключён аккаунт @%s", account.username)
        return account

    def refresh_token(
        self,
        *,
        force: bool = False,
        margin_hours: int = TOKEN_REFRESH_MARGIN_HOURS,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Refresh the long-lived token at most once, and only when due.

        ``force=True`` is used by the manual button.  The scheduler calls with
        the default so a token with plenty of lifetime left is left untouched.
        A failed refresh never changes the active account or the stored token.
        """
        if not self._refresh_lock.acquire(blocking=False):
            raise ThreadsAPIError("Обновление токена уже выполняется.")
        try:
            token = self.secrets.get("threads_access_token")
            if not token:
                raise ThreadsAPIError("Токен Threads не задан.")
            if not force and not self.needs_token_refresh(
                margin_hours=margin_hours, now=now
            ):
                log.info("Обновление токена не требуется: срок действия ещё не близок")
                return {}
            payload = ThreadsAPI.refresh_long_lived(token)
            new_token = str(payload.get("access_token") or "").strip()
            if not new_token:
                raise ThreadsAPIError("Meta не вернула новый access token.")
            expires = expiration_from_payload(payload)
            self.last_secret_warning = ""
            try:
                self.secrets.set("threads_access_token", new_token)
            except Exception as exc:  # noqa: BLE001
                # SecretStore still keeps the new token in memory.
                self.last_secret_warning = str(exc) or (
                    "Обновлённый токен сохранён только до закрытия приложения."
                )
                log.warning(
                    "Обновлённый токен сохранён только в памяти: %s",
                    self._safe_error(exc, token=new_token),
                )
            effective: datetime | None = None
            with self.db.session() as session:
                account = session.scalar(
                    select(Account)
                    .where(
                        Account.is_active.is_(True),
                        Account.threads_user_id != DEMO_PROFILE["id"],
                    )
                    .order_by(Account.updated_at.desc())
                )
                if account is None:
                    expected = str(self.settings.get("threads_user_id") or "")
                    if expected:
                        account = session.scalar(
                            select(Account).where(
                                Account.threads_user_id == expected
                            )
                        )
                if account is not None:
                    if expires is not None:
                        account.token_expires_at = expires
                    account.updated_at = utcnow()
                    effective = as_utc(account.token_expires_at)
                elif expires is not None:
                    effective = as_utc(expires)
            if effective is not None:
                self.settings.set(
                    "threads_token_expires_at", effective.isoformat()
                )
            # If expires_in is absent and no known expiry exists, the setting is
            # intentionally left untouched instead of being cleared.
            log.info("Долгоживущий токен Threads обновлён")
            return payload
        finally:
            self._refresh_lock.release()

    def disconnect(self) -> None:
        # ENV is never touched here: it belongs to the user's shell, not the app.
        self.secrets.delete("threads_access_token")
        with self.db.session() as session:
            accounts = session.scalars(
                select(Account).where(Account.threads_user_id != DEMO_PROFILE["id"])
            ).all()
            for account in accounts:
                account.is_active = False
                account.token_expires_at = None
        self.settings.set_many(
            {"demo_mode": True, "threads_token_expires_at": ""}
        )
        self.ensure_demo_account()
        log.info("Аккаунт Threads отключён")

    # ----------------------------------------------------------------- sync
    def sync_profile(self, *, demo: bool | None = None) -> Account:
        demo = self.settings.get_bool("demo_mode", True) if demo is None else demo
        if demo:
            return self.ensure_demo_account()
        self._require_real_sync_access()
        api = self.api()
        profile = api.get_me()
        followers = None
        try:
            values = ThreadsAPI.parse_insights(
                api.user_insights(("followers_count", "views", "likes", "replies", "reposts"))
            )
            followers = values.get("followers_count")
        except ThreadsAPIError as exc:
            note_rate_limit(self.settings, exc)
            log.info("Профильные insights недоступны: %s", self._safe_error(exc))
        same_account = str(self.settings.get("threads_user_id") or "") == str(
            profile.get("id") or ""
        )
        with self.db.session() as session:
            user_id = str(profile.get("id"))
            account = session.scalar(
                select(Account).where(Account.threads_user_id == user_id)
            )
            if account is None:
                account = Account(threads_user_id=user_id)
                session.add(account)
            account.username = str(profile.get("username") or "")
            account.name = str(profile.get("name") or "")
            account.biography = str(profile.get("threads_biography") or "")
            account.profile_picture_url = str(profile.get("threads_profile_picture_url") or "")
            account.is_verified = bool(profile.get("is_verified"))
            if followers is not None:
                account.followers_count = followers
            account.is_active = True
            account.updated_at = utcnow()
        if account.token_expires_at:
            expiry_setting = account.token_expires_at.isoformat()
        elif same_account:
            # Keep a legacy known expiry for this same account; never copy it
            # to a different account that happens to own the current token.
            expiry_setting = str(
                self.settings.get("threads_token_expires_at") or ""
            )
        else:
            expiry_setting = ""
        self.settings.set_many(
            {
                "threads_user_id": user_id,
                "threads_username": account.username,
                "threads_token_expires_at": expiry_setting,
                "last_account_sync": utcnow().isoformat(),
            }
        )
        return account

    def sync_own_posts(self, *, limit: int = 50, with_insights: bool = True) -> dict[str, int]:
        if self.settings.get_bool("demo_mode", True):
            account = self.ensure_demo_account()
            with self.db.session() as session:
                fetched = int(
                    session.scalar(
                        select(func.count(OwnPost.id)).where(OwnPost.account_id == account.id)
                    )
                    or 0
                )
            return {"fetched": fetched, "inserted": 0, "updated": 0}
        self._require_real_sync_access()
        api = self.api()
        run_id = self._start_run("own_posts")
        fetched = inserted = updated = 0
        insights_paused = False
        try:
            account = self.active_account()
            if account is None:
                account = self.sync_profile(demo=False)
            posts = api.get_own_posts(limit=limit, since=utcnow() - timedelta(days=180))
            fetched = len(posts)
            with self.db.session() as session:
                db_account = session.scalar(
                    select(Account).where(Account.threads_user_id == account.threads_user_id)
                )
                if db_account is None:
                    raise RuntimeError("Аккаунт исчез из базы.")
                for index, item in enumerate(posts):
                    external_id = str(item.get("id") or "")
                    if not external_id:
                        continue
                    post = session.scalar(
                        select(OwnPost).where(
                            OwnPost.account_id == db_account.id,
                            OwnPost.external_id == external_id,
                        )
                    )
                    is_new = post is None
                    if post is None:
                        post = OwnPost(account_id=db_account.id, external_id=external_id)
                        session.add(post)
                    post.text = str(item.get("text") or "")
                    post.permalink = str(item.get("permalink") or "")
                    post.topic_tag = str(item.get("topic_tag") or "")
                    post.media_type = str(item.get("media_type") or "")
                    post.published_at = parse_datetime(item.get("timestamp"))
                    post.topic = classify_topic(post.text, post.topic_tag)
                    post.format = classify_format(post.text)
                    post.last_synced_at = utcnow()
                    post.raw_json = item
                    if is_new:
                        inserted += 1
                    else:
                        updated += 1
                    if with_insights and index < 30 and not insights_paused:
                        try:
                            values = ThreadsAPI.parse_insights(api.media_insights(external_id))
                            post.views = values.get("views", post.views)
                            post.likes = values.get("likes", post.likes)
                            post.replies = values.get("replies", post.replies)
                            post.reposts = values.get("reposts", post.reposts)
                            post.quotes = values.get("quotes", post.quotes)
                            post.shares = values.get("shares", post.shares)
                        except ThreadsAPIError as exc:
                            note_rate_limit(self.settings, exc)
                            log.info(
                                "Insights для %s недоступны: %s",
                                external_id,
                                self._safe_error(exc),
                            )
                            if exc.is_rate_limited:
                                # Stop enriching this batch; the remaining
                                # posts are still stored without metrics.
                                insights_paused = True
                db_account.updated_at = utcnow()
            self.settings.set("last_account_sync", utcnow().isoformat())
            self._finish_run(run_id, "ok", fetched, inserted, updated, "")
            return {"fetched": fetched, "inserted": inserted, "updated": updated}
        except Exception as exc:
            if isinstance(exc, ThreadsAPIError):
                note_rate_limit(self.settings, exc)
            self._finish_run(
                run_id, "error", fetched, inserted, updated, self._safe_error(exc)
            )
            raise

    # -------------------------------------------------------------- analysis
    def analyze_account(self, ai: AIService) -> AccountAnalysis:
        account = self.sync_profile()
        with self.db.session() as session:
            db_account = session.scalar(
                select(Account).where(Account.threads_user_id == account.threads_user_id)
            )
            if db_account is None:
                raise RuntimeError("Аккаунт не найден.")
            account_id = db_account.id
            profile = {
                "id": db_account.threads_user_id,
                "username": db_account.username,
                "name": db_account.name,
                "threads_biography": db_account.biography,
                "followers_count": db_account.followers_count,
            }
            posts = list(
                session.scalars(
                    select(OwnPost)
                    .where(OwnPost.account_id == account_id)
                    .order_by(OwnPost.published_at.desc())
                    .limit(40)
                ).all()
            )
            for post in posts:
                session.expunge(post)
        # Close the read transaction before the external AI call.  The
        # detached snapshots above contain everything the prompt needs.
        data = ai.analyze_account(profile, posts)
        with self.db.session() as session:
            if session.get(Account, account_id) is None:
                # The account disappeared while the AI request was running;
                # keep the analysis without a dangling foreign key.
                account_id = None
            analysis = AccountAnalysis(
                account_id=account_id,
                topics=data.get("topics", []),
                audience=data.get("audience", ""),
                tone=data.get("tone", ""),
                presentation=data.get("presentation", ""),
                best_topics=data.get("best_topics", []),
                best_formats=data.get("best_formats", []),
                summary=data.get("summary", ""),
                style_prompt=data.get("style_prompt", ""),
                model=ai.model if ai.configured else "локальная эвристика",
                source=str(data.get("source", "heuristic")),
            )
            session.add(analysis)
            session.flush()
            session.expunge(analysis)
            return analysis

    # ---------------------------------------------------------------- helpers
    def _start_run(self, run_type: str) -> int:
        with self.db.session() as session:
            run = SyncRun(run_type=run_type)
            session.add(run)
            session.flush()
            return run.id

    def _finish_run(
        self, run_id: int, status: str, fetched: int, inserted: int, updated: int, message: str
    ) -> None:
        with self.db.session() as session:
            run = session.get(SyncRun, run_id)
            if run:
                run.status = status
                run.fetched = fetched
                run.inserted = inserted
                run.updated = updated
                run.message = message
                run.finished_at = utcnow()
