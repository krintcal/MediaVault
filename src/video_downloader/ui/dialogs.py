"""Shared UI dialogs and lightweight presentation helpers for MediaVault."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from video_downloader.models import ImageItem

CONTROL_HEIGHT = 36


def reveal_in_finder(path_str: str) -> None:
    """Highlight a downloaded file or open a folder in macOS Finder."""
    target = Path(path_str).expanduser()
    if sys.platform == "darwin" and target.exists():
        subprocess.Popen(["open", "-R", str(target)])
        return
    folder = target if target.is_dir() else target.parent
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


def short_path(path_str: str, max_len: int = 38) -> str:
    home = str(Path.home())
    display = path_str.replace(home, "~", 1) if path_str.startswith(home) else path_str
    if len(display) <= max_len:
        return display
    return f"...{display[-(max_len - 3):]}"


def make_placeholder_icon(label: str = "IMG", bg: str = "#1e293b", fg: str = "#94a3b8") -> QIcon:
    pixmap = QPixmap(116, 82)
    pixmap.fill(QColor(bg))
    painter = QPainter(pixmap)
    painter.setPen(QColor(fg))
    painter.drawRect(0, 0, 115, 81)
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, label)
    painter.end()
    return QIcon(pixmap)


def make_swatch_icon(bg_hex: str, accent_hex: str) -> QIcon:
    pix = QPixmap(20, 20)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(QColor(accent_hex))
    painter.setBrush(QColor(bg_hex))
    painter.drawEllipse(2, 2, 16, 16)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(accent_hex))
    painter.drawEllipse(6, 6, 8, 8)
    painter.end()
    return QIcon(pix)


def format_user_error(error_msg: str) -> str:
    lower = error_msg.lower()
    if "sign in to confirm" in lower or "cookies" in lower:
        return (
            f"{error_msg}\n\n"
            "提示：该站点要求登录态验证。请点击左下角「设置」，将登录态设为 Chrome / Safari "
            "（或导入 cookies.txt）后重试。"
        )
    if "unexpected_eof_while_reading" in lower or "ssl" in lower or "proxy" in lower:
        return (
            f"{error_msg}\n\n"
            "提示：目标站点在 TLS 握手时断开连接。请在「设置」中显式填写本地代理地址后重试。"
        )
    return error_msg


class BatchQueueDialog(QDialog):
    """Dialog for pasting multiple video URLs to download via the concurrent queue."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("批量链接队列下载")
        self.resize(560, 340)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        hint = QLabel("每行粘贴一个视频/音频网页链接，将按当前输出格式与保存目录并发入队下载：")
        hint.setObjectName("sectionTitle")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.text_edit = QPlainTextEdit()
        self.text_edit.setPlaceholderText("https://www.bilibili.com/video/...\nhttps://www.youtube.com/watch?v=...")
        layout.addWidget(self.text_edit, stretch=1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("开始批量下载")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def urls(self) -> list[str]:
        lines = [line.strip() for line in self.text_edit.toPlainText().splitlines()]
        return [line for line in lines if line.startswith(("http://", "https://"))]


class ImagePreviewDialog(QDialog):
    """Modal dialog showing a larger preview of a discovered webpage image (supports async load)."""

    def __init__(self, item: ImageItem, raw_bytes: bytes | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"图片预览 - {item.filename}")
        self.resize(680, 520)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        self._img_lbl = QLabel("正在加载原图..." if raw_bytes is None else "无法加载预览")
        self._img_lbl.setObjectName("thumbnailBox")
        self._img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if raw_bytes:
            self.set_image_bytes(raw_bytes)
        layout.addWidget(self._img_lbl, stretch=1)

        dim = f"{item.width}×{item.height}" if (item.width and item.height) else "未知尺寸"
        info_lbl = QLabel(f"格式：{item.ext.upper()}  |  尺寸：{dim}  |  地址：{item.url[:90]}")
        info_lbl.setObjectName("metaText")
        info_lbl.setWordWrap(True)
        layout.addWidget(info_lbl)

        btn_row = QHBoxLayout()
        copy_btn = QPushButton("复制图片链接")
        copy_btn.setFixedHeight(34)
        copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(item.url))
        close_btn = QPushButton("关闭")
        close_btn.setFixedHeight(34)
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(copy_btn)
        btn_row.addStretch()
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

    def set_image_bytes(self, raw_bytes: bytes) -> None:
        pix = QPixmap()
        if pix.loadFromData(raw_bytes):
            scaled = pix.scaled(
                640,
                400,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._img_lbl.setPixmap(scaled)
        else:
            self._img_lbl.setText("无法解码图片")

    def set_load_failed(self) -> None:
        self._img_lbl.setText("原图加载失败，请检查代理或目标防盗链")
