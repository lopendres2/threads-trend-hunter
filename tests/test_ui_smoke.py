from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None


@unittest.skipIf(QApplication is None, "PySide6 is not installed")
class UISmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_main_window_pages_render(self):
        from threads_trend_hunter.context import create_context
        from threads_trend_hunter.ui.main_window import MainWindow

        with tempfile.TemporaryDirectory() as tmp:
            context = create_context(Path(tmp), test_mode=True)
            context.bootstrap_demo()
            window = MainWindow(context)
            window.show()
            self.app.processEvents()
            for key in window.pages:
                window.navigate(key)
                self.app.processEvents()
            window.close()
            context.shutdown()


if __name__ == "__main__":
    unittest.main()
