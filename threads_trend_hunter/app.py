"""Desktop entry point."""

from __future__ import annotations

import logging
import sys

from PySide6.QtCore import QLocale, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMessageBox

from .context import create_context
from .ui.main_window import MainWindow
from .ui.theme import APP_QSS

log = logging.getLogger("threads_trend_hunter")


def _app_icon() -> QIcon:
    pixmap = QPixmap(128, 128)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#e07a5f"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(4, 4, 120, 120, 30, 30)
    painter.setPen(QColor("#1a100d"))
    font = QFont("DejaVu Sans")
    font.setPointSize(54)
    font.setWeight(QFont.Weight.Black)
    painter.setFont(font)
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "T")
    painter.end()
    return QIcon(pixmap)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    QLocale.setDefault(QLocale(QLocale.Language.Russian, QLocale.Country.Russia))
    app = QApplication(argv)
    app.setApplicationName("Threads Trend Hunter")
    app.setOrganizationName("ThreadsTrendHunter")
    app.setWindowIcon(_app_icon())
    app.setStyle("Fusion")
    app.setStyleSheet(APP_QSS)

    try:
        context = create_context()
        context.bootstrap_demo()
    except Exception as exc:  # noqa: BLE001
        log.exception("Не удалось запустить приложение")
        QMessageBox.critical(
            None,
            "Threads Trend Hunter",
            f"Не удалось инициализировать приложение:\n{exc}",
        )
        return 1

    def handle_exception(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        log.critical("Необработанное исключение", exc_info=(exc_type, exc_value, exc_tb))
        QMessageBox.critical(
            None,
            "Неожиданная ошибка",
            f"{exc_type.__name__}: {exc_value}\n\nПодробности сохранены в логе.",
        )

    sys.excepthook = handle_exception
    window = MainWindow(context)
    window.show()
    try:
        context.scheduler.start()
    except Exception:
        log.exception("Не удалось запустить планировщик")
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
