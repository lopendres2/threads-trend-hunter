"""Local database backups."""

from __future__ import annotations

import logging
import shutil
from datetime import datetime
from pathlib import Path

from ..config import AppConfig
from ..db import Database
from ..utils import utcnow

log = logging.getLogger("threads_trend_hunter.backup")


class BackupService:
    def __init__(self, db: Database, config: AppConfig) -> None:
        self.db = db
        self.config = config

    def create(self, *, label: str = "manual", keep: int = 30) -> Path:
        stamp = utcnow().strftime("%Y%m%d_%H%M%S")
        destination = self.config.backup_dir / f"trend_hunter_{label}_{stamp}.db"
        self.db.backup(destination)
        log.info("Резервная копия создана: %s", destination)
        self._prune(keep)
        return destination

    def list(self) -> list[dict]:
        items = []
        for path in sorted(self.config.backup_dir.glob("trend_hunter_*.db"), reverse=True):
            try:
                stat = path.stat()
                items.append(
                    {
                        "path": path,
                        "name": path.name,
                        "size": stat.st_size,
                        "created_at": datetime.fromtimestamp(stat.st_mtime),
                    }
                )
            except OSError:
                continue
        return items

    def _prune(self, keep: int) -> None:
        files = sorted(self.config.backup_dir.glob("trend_hunter_*.db"), reverse=True)
        for path in files[keep:]:
            try:
                path.unlink()
            except OSError:
                pass

    def restore(self, backup_path: Path) -> Path:
        """Replace the current DB with a backup and keep a safety copy first.

        The caller must restart the application after restoring.
        """
        backup_path = Path(backup_path)
        if not backup_path.is_file():
            raise FileNotFoundError(backup_path)
        safety = self.create(label="before_restore")
        self.db.dispose()
        shutil.copy2(backup_path, self.config.db_path)
        log.warning("База восстановлена из %s (страховка: %s)", backup_path, safety)
        return safety
