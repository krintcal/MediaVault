"""Desktop floating URL drop target and system-tray icon helpers for MediaVault."""

from __future__ import annotations

from urllib.parse import urlparse

from PySide6.QtCore import QMimeData, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QIcon, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QMenu, QWidget

from video_downloader.ui.icons import render_svg_icon
from video_downloader.ui.styles import ThemePalette, get_theme


def extract_dropped_urls(mime: QMimeData | None) -> list[str]:
    """Extract deduplicated http/https URLs from a Qt drag-and-drop QMimeData payload."""
    if mime is None:
        return []
    candidates: list[str] = []
    if mime.hasUrls():
        for qurl in mime.urls():
            s = qurl.toString().strip()
            if s:
                candidates.append(s)
    if mime.hasText():
        for line in mime.text().splitlines():
            s = line.strip()
            if s:
                candidates.append(s)

    seen: set[str] = set()
    valid: list[str] = []
    for raw in candidates:
        parsed = urlparse(raw)
        if parsed.scheme in {"http", "https"} and parsed.netloc and raw not in seen:
            seen.add(raw)
            valid.append(raw)
    return valid


def build_tray_icon(theme: ThemePalette) -> QIcon:
    """Create a crisp menu-bar / system-tray icon matching the current theme."""
    return render_svg_icon("history", size=20, color=theme.accent)


class DropFloatingWidget(QWidget):
    """Always-on-top compact floating drop pill for dragging links straight into the download queue."""

    urls_dropped = Signal(list)  # list[str]
    open_main_requested = Signal()
    hide_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAcceptDrops(True)
        self.setFixedSize(136, 44)
        self.setToolTip("拖入视频链接即可后台静默加入下载队列（双击打开主窗口）")

        self._theme: ThemePalette = get_theme("obsidian")
        self._drag_hover = False
        self._flash_text = ""
        self._drag_pos: QPoint | None = None

        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.setInterval(1800)
        self._flash_timer.timeout.connect(self._clear_flash)

    def apply_theme(self, theme: ThemePalette) -> None:
        self._theme = theme
        self.update()

    def flash_enqueued(self, count: int = 1) -> None:
        self._flash_text = f"已入队 +{count}"
        self._flash_timer.start()
        self.update()

    def _clear_flash(self) -> None:
        self._flash_text = ""
        self.update()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # type: ignore[override]
        if extract_dropped_urls(event.mimeData()):
            self._drag_hover = True
            self.update()
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, _event) -> None:  # type: ignore[override]
        self._drag_hover = False
        self.update()

    def dropEvent(self, event: QDropEvent) -> None:  # type: ignore[override]
        self._drag_hover = False
        urls = extract_dropped_urls(event.mimeData())
        if urls:
            self.flash_enqueued(len(urls))
            self.urls_dropped.emit(urls)
            event.acceptProposedAction()
        else:
            self.update()
            event.ignore()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
        elif event.button() == Qt.MouseButton.RightButton:
            menu = QMenu(self)
            show_act = menu.addAction("显示 MediaVault 主窗口")
            hide_act = menu.addAction("隐藏悬浮拖拽球")
            chosen = menu.exec(event.globalPosition().toPoint())
            if chosen == show_act:
                self.open_main_requested.emit()
            elif chosen == hide_act:
                self.hide_requested.emit()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:  # type: ignore[override]
        self._drag_pos = None

    def mouseDoubleClickEvent(self, _event: QMouseEvent) -> None:  # type: ignore[override]
        self.open_main_requested.emit()

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        bg = QColor(self._theme.card_bg)
        bg.setAlpha(242)
        border = QColor(self._theme.accent if (self._drag_hover or self._flash_text) else self._theme.card_border)
        painter.setBrush(bg)
        painter.setPen(QPen(border, 1.8 if self._drag_hover else 1.2))
        painter.drawRoundedRect(1, 1, self.width() - 2, self.height() - 2, 21, 21)

        # Accent status dot
        dot_color = QColor(self._theme.ok_text if self._flash_text else self._theme.accent)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(dot_color)
        painter.drawEllipse(14, 17, 10, 10)

        label = self._flash_text or ("松手静默下载" if self._drag_hover else "拖入链接下载")
        painter.setPen(QColor(self._theme.text_primary))
        painter.drawText(30, 0, self.width() - 38, self.height(), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, label)
        painter.end()
