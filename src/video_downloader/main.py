"""Application entry point for MediaVault (including macOS Dock URL drag-and-drop)."""

from __future__ import annotations

import sys

from PySide6.QtCore import QEvent, Signal
from PySide6.QtGui import QFileOpenEvent, QIcon
from PySide6.QtWidgets import QApplication

from video_downloader.settings import load_settings
from video_downloader.ui.main_window import MainWindow
from video_downloader.ui.styles import build_app_stylesheet, resolve_ui_asset


class MediaVaultApplication(QApplication):
    """QApplication subclass capturing macOS Dock URL drops via QEvent.FileOpen."""

    dock_url_dropped = Signal(str)

    def event(self, event: QEvent) -> bool:  # type: ignore[override]
        if event.type() == QEvent.Type.FileOpen and isinstance(event, QFileOpenEvent):
            url_str = event.url().toString().strip()
            if url_str.startswith(("http://", "https://")):
                self.dock_url_dropped.emit(url_str)
                return True
        return super().event(event)


def main() -> int:
    app = MediaVaultApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("MediaVault")

    settings = load_settings()
    app.setStyleSheet(build_app_stylesheet(settings.theme))

    icon_path = resolve_ui_asset("app_icon.png")
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    window = MainWindow()
    app.dock_url_dropped.connect(window.enqueue_dropped_url)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
