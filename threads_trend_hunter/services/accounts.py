"""Account connection, profile sync and own-post statistics."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select

from ..config import SecretStore
from ..db import Database
from ..integrations.demo import DEMO_PROFILE, demo_own_posts
from ..integrations.threads_api import ThreadsAPI, ThreadsAPIError, expiration_from_payload
from ..models import Account, AccountAnalysis, OwnPost, SyncRun
from ..utils import parse_datetime, utcnow
from .ai import AIService
from .scoring import classify_format, classify_topic
from .settings import SettingsService

log = logging.getLogger("threads_trend_hunter.accounts")


class AccountService:
    def __init__(self, db: Database, settings: SettingsService, secrets: SecretStore) -> None:
        self.db = db
        self.settings = settings
        self.secrets = secrets
        self.last_secret_warning = ""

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

    def has_api_access(self) -> bool:
        return bool(self.secrets.get("threads_access_token"))

    def api(self) -> ThreadsAPI:
        token = self.secrets.get("threads_access_token")
        if not token:
            raise ThreadsAPIError("Токен Threads не задан. Подключите аккаунт в настройках.")
        account = self.active_account()
        user_id = account.threads_user_id if account else "me"
        return ThreadsAPI(token, user_id or "me")

    def latest_analysis(self, account_id: int | None = None) -> AccountAnalysis | None:
        with self.db.session() as session:
            query = select(AccountAnalysis)
            if account_id is not None:
                query = query.where(AccountAnalysis.account_id == account_id)
            return session.scalars(
                query.order_by(AccountAnalysis.created_at.desc()).limit(1)
            ).first()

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
    def connect_with_token(self, token: str) -> Account:
        token = (token or "").strip()
        if not token:
            raise ThreadsAPIError("Вставьте access token Threads.")
        api = ThreadsAPI(token, "me")
        profile = api.get_me()
        followers = None
        try:
            insights = api.user_insights(("followers_count",))
            values = ThreadsAPI.parse_insights(insights)
            followers = values.get("followers_count")
        except ThreadsAPIError as exc:
            log.info("Не удалось получить followers_count: %s", exc)
        user_id = str(profile.get("id") or "")
        if not user_id:
            raise ThreadsAPIError("Meta не вернула id пользователя.")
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
            account.is_active = True
            account.updated_at = utcnow()
        self.last_secret_warning = ""
        try:
            self.secrets.set("threads_access_token", token)
        except Exception as exc:
            # SecretStore saves in memory as a last resort; keep the connection
            # usable for this session, but make the lost persistence explicit.
            self.last_secret_warning = str(exc) or (
                "Токен сохранён только до закрытия приложения."
            )
            log.warning("Токен сохранён только в памяти: %s", exc)
        self.settings.set_many(
            {
                "demo_mode": False,
                "threads_user_id": user_id,
                "threads_username": account.username,
                "onboarding_done": True,
            }
        )
        log.info("Подключён аккаунт @%s", account.username)
        return account

    def refresh_token(self) -> dict[str, Any]:
        token = self.secrets.get("threads_access_token")
        if not token:
            raise ThreadsAPIError("Токен Threads не задан.")
        payload = ThreadsAPI.refresh_long_lived(token)
        new_token = str(payload["access_token"])
        self.secrets.set("threads_access_token", new_token)
        expires = expiration_from_payload(payload)
        if expires:
            self.settings.set("threads_token_expires_at", expires.isoformat())
        log.info("Долгоживущий токен Threads обновлён")
        return payload

    def disconnect(self) -> None:
        self.secrets.delete("threads_access_token")
        with self.db.session() as session:
            accounts = session.scalars(
                select(Account).where(Account.threads_user_id != DEMO_PROFILE["id"])
            ).all()
            for account in accounts:
                account.is_active = False
        self.settings.set("demo_mode", True)
        self.ensure_demo_account()
        log.info("Аккаунт Threads отключён")

    # ----------------------------------------------------------------- sync
    def sync_profile(self, *, demo: bool | None = None) -> Account:
        demo = self.settings.get_bool("demo_mode", True) if demo is None else demo
        if demo or not self.has_api_access():
            return self.ensure_demo_account()
        api = self.api()
        profile = api.get_me()
        followers = None
        try:
            values = ThreadsAPI.parse_insights(
                api.user_insights(("followers_count", "views", "likes", "replies", "reposts"))
            )
            followers = values.get("followers_count")
        except ThreadsAPIError as exc:
            log.info("Профильные insights недоступны: %s", exc)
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
        self.settings.set_many(
            {
                "threads_user_id": user_id,
                "threads_username": account.username,
                "last_account_sync": utcnow().isoformat(),
            }
        )
        return account

    def sync_own_posts(self, *, limit: int = 50, with_insights: bool = True) -> dict[str, int]:
        if self.settings.get_bool("demo_mode", True) or not self.has_api_access():
            account = self.ensure_demo_account()
            with self.db.session() as session:
                fetched = int(
                    session.scalar(
                        select(func.count(OwnPost.id)).where(OwnPost.account_id == account.id)
                    )
                    or 0
                )
            return {"fetched": fetched, "inserted": 0, "updated": 0}
        api = self.api()
        run_id = self._start_run("own_posts")
        fetched = inserted = updated = 0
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
                    if with_insights and index < 30:
                        try:
                            values = ThreadsAPI.parse_insights(api.media_insights(external_id))
                            post.views = values.get("views", post.views)
                            post.likes = values.get("likes", post.likes)
                            post.replies = values.get("replies", post.replies)
                            post.reposts = values.get("reposts", post.reposts)
                            post.quotes = values.get("quotes", post.quotes)
                            post.shares = values.get("shares", post.shares)
                        except ThreadsAPIError as exc:
                            log.info("Insights для %s недоступны: %s", external_id, exc)
                db_account.updated_at = utcnow()
            self.settings.set("last_account_sync", utcnow().isoformat())
            self._finish_run(run_id, "ok", fetched, inserted, updated, "")
            return {"fetched": fetched, "inserted": inserted, "updated": updated}
        except Exception as exc:
            self._finish_run(run_id, "error", fetched, inserted, updated, str(exc))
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
            profile = {
                "id": db_account.threads_user_id,
                "username": db_account.username,
                "name": db_account.name,
                "threads_biography": db_account.biography,
                "followers_count": db_account.followers_count,
            }
            posts = session.scalars(
                select(OwnPost)
                .where(OwnPost.account_id == db_account.id)
                .order_by(OwnPost.published_at.desc())
                .limit(40)
            ).all()
            data = ai.analyze_account(profile, list(posts))
            analysis = AccountAnalysis(
                account_id=db_account.id,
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
