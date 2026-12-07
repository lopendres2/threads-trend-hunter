"""Database engine and session helpers."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from .models import Base

log = logging.getLogger("threads_trend_hunter.db")


class Database:
    def __init__(self, url: str) -> None:
        self.url = url
        self.engine = create_engine(
            url,
            future=True,
            connect_args={"check_same_thread": False, "timeout": 30},
        )

        @event.listens_for(self.engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):  # noqa: ANN001
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.close()

        self.session_factory = sessionmaker(
            bind=self.engine, expire_on_commit=False, autoflush=False, future=True
        )

    def create_all(self) -> None:
        Base.metadata.create_all(self.engine)

    @contextmanager
    def session(self) -> Session:
        session = self.session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def backup(self, destination: Path) -> Path:
        """Consistent SQLite backup using the native backup API."""
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        source = self.engine.raw_connection()
        target = None
        try:
            import sqlite3

            target = sqlite3.connect(destination)
            source.driver_connection.backup(target)
            target.commit()
        finally:
            if target is not None:
                target.close()
            source.close()
        return destination

    def dispose(self) -> None:
        self.engine.dispose()
