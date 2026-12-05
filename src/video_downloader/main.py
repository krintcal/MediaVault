"""Application entry point for MediaVault."""

from __future__ import annotations

import sys

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from video_downloader.settings import load_settings
from video_downloader.ui.main_window import MainWindow
from video_downloader.ui.styles import build_app_stylesheet, resolve_ui_asset


def main() -> int:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("MediaVault")

    settings = load_settings()
    app.setStyleSheet(build_app_stylesheet(settings.theme))

    icon_path = resolve_ui_asset("app_icon.png")
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
