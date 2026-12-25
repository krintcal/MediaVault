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
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from video_downloader.models import ImageItem, PlaylistEntry, PlaylistInfo
from video_downloader.ui.widgets import CleanComboBox

CONTROL_HEIGHT = 36


def reveal_in_finder(path_str: str) -> None:
    """Highlight a downloaded file or open a folder in macOS Finder / Windows Explorer / Linux."""
    target = Path(path_str).expanduser()
    if sys.platform == "darwin" and target.exists():
        subprocess.Popen(["open", "-R", str(target)])
        return
    if sys.platform == "win32" and target.exists():
        if target.is_dir():
            subprocess.Popen(["explorer", str(target)])
        else:
            subprocess.Popen(["explorer", f"/select,{target}"])
        return
    folder = target if target.is_dir() else target.parent
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


def open_url_in_chrome(url: str) -> None:
    """Open a webpage in the user's real Chrome/Edge browser (or default OS browser) for manual login."""
    if sys.platform == "darwin" and Path("/Applications/Google Chrome.app").exists():
        subprocess.Popen(["open", "-a", "Google Chrome", url])
        return
    if sys.platform == "win32":
        from video_downloader.sniffer import find_system_chromium

        browser = find_system_chromium()
        if browser:
            subprocess.Popen([browser, url])
            return
    QDesktopServices.openUrl(QUrl(url))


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


class PlaylistPickerDialog(QDialog):
    """Searchable multi-select picker for playlists, multi-P videos, and channel listings."""

    def __init__(
        self,
        playlist: PlaylistInfo,
        default_container: str = "mp4",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._playlist = playlist
        self.setWindowTitle(f"合集 / 播放列表选集 - {playlist.title[:40]}")
        self.resize(660, 520)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        # Header
        header_row = QHBoxLayout()
        title_lbl = QLabel(playlist.title)
        title_lbl.setObjectName("videoTitle")
        title_lbl.setWordWrap(True)
        meta_pill = QLabel(f"{playlist.extractor} · 共 {len(playlist.entries)} 集")
        meta_pill.setObjectName("badgePill")
        header_row.addWidget(title_lbl, stretch=1)
        header_row.addWidget(meta_pill)
        layout.addLayout(header_row)

        # Search + selection toolbar
        tool_row = QHBoxLayout()
        tool_row.setSpacing(8)
        self.search_input = QLineEdit()
        self.search_input.setFixedHeight(34)
        self.search_input.setPlaceholderText("按标题关键词筛选分 P / 单集...")
        self.search_input.textChanged.connect(self._apply_search_filter)

        self.count_pill = QLabel("")
        self.count_pill.setObjectName("badgePill")

        sel_all_btn = QPushButton("全选")
        sel_all_btn.setFixedHeight(32)
        sel_all_btn.clicked.connect(lambda: self._set_visible_checked(True))

        sel_none_btn = QPushButton("取消全选")
        sel_none_btn.setFixedHeight(32)
        sel_none_btn.clicked.connect(lambda: self._set_visible_checked(False))

        invert_btn = QPushButton("反选")
        invert_btn.setFixedHeight(32)
        invert_btn.clicked.connect(self._invert_visible_checked)

        tool_row.addWidget(self.search_input, stretch=1)
        tool_row.addWidget(self.count_pill)
        tool_row.addWidget(sel_all_btn)
        tool_row.addWidget(sel_none_btn)
        tool_row.addWidget(invert_btn)
        layout.addLayout(tool_row)

        # Checkable entry list
        self.entry_list = QListWidget()
        self.entry_list.setObjectName("imageGallery")
        for entry in playlist.entries:
            dur = f"  ({entry.human_duration})" if entry.human_duration else ""
            item = QListWidgetItem(f"{entry.index:02d} · {entry.title}{dur}")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            item.setToolTip(entry.url)
            item.setData(Qt.ItemDataRole.UserRole, entry)
            self.entry_list.addItem(item)
        self.entry_list.itemChanged.connect(self._update_count)
        layout.addWidget(self.entry_list, stretch=1)

        # Footer: format + subtitle + actions
        footer_row = QHBoxLayout()
        footer_row.setSpacing(10)

        self.container_combo = CleanComboBox()
        self.container_combo.setFixedHeight(CONTROL_HEIGHT)
        for text, val in (
            ("MP4（推荐）", "mp4"),
            ("MKV（无损）", "mkv"),
            ("WebM", "webm"),
            ("仅音频 MP3", "mp3"),
            ("仅音频 M4A", "m4a"),
        ):
            self.container_combo.addItem(text, userData=val)
            if val == default_container:
                self.container_combo.setCurrentIndex(self.container_combo.count() - 1)

        self.sub_combo = CleanComboBox()
        self.sub_combo.setFixedHeight(CONTROL_HEIGHT)
        for text, val in (
            ("不下载字幕", "none"),
            ("外挂字幕 (.srt)", "external_srt"),
            ("外挂字幕 (.vtt)", "external_vtt"),
            ("内嵌字幕", "embed"),
        ):
            self.sub_combo.addItem(text, userData=val)

        cancel_btn = QPushButton("取消")
        cancel_btn.setFixedHeight(CONTROL_HEIGHT)
        cancel_btn.clicked.connect(self.reject)

        self.confirm_btn = QPushButton("加入并发下载队列")
        self.confirm_btn.setObjectName("primaryButton")
        self.confirm_btn.setFixedHeight(CONTROL_HEIGHT)
        self.confirm_btn.setMinimumWidth(148)
        self.confirm_btn.clicked.connect(self.accept)

        footer_row.addWidget(self.container_combo)
        footer_row.addWidget(self.sub_combo)
        footer_row.addStretch()
        footer_row.addWidget(cancel_btn)
        footer_row.addWidget(self.confirm_btn)
        layout.addLayout(footer_row)

        self._update_count()

    def _apply_search_filter(self, text: str) -> None:
        kw = text.strip().lower()
        for idx in range(self.entry_list.count()):
            item = self.entry_list.item(idx)
            if item is None:
                continue
            item.setHidden(bool(kw) and kw not in item.text().lower())

    def _set_visible_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.entry_list.blockSignals(True)
        for idx in range(self.entry_list.count()):
            item = self.entry_list.item(idx)
            if item is not None and not item.isHidden():
                item.setCheckState(state)
        self.entry_list.blockSignals(False)
        self._update_count()

    def _invert_visible_checked(self) -> None:
        self.entry_list.blockSignals(True)
        for idx in range(self.entry_list.count()):
            item = self.entry_list.item(idx)
            if item is not None and not item.isHidden():
                new_state = (
                    Qt.CheckState.Unchecked
                    if item.checkState() == Qt.CheckState.Checked
                    else Qt.CheckState.Checked
                )
                item.setCheckState(new_state)
        self.entry_list.blockSignals(False)
        self._update_count()

    def _update_count(self) -> None:
        selected = len(self.selected_entries())
        total = self.entry_list.count()
        self.count_pill.setText(f"已选 {selected} / 共 {total} 集")
        self.confirm_btn.setEnabled(selected > 0)

    def selected_entries(self) -> list[PlaylistEntry]:
        out: list[PlaylistEntry] = []
        for idx in range(self.entry_list.count()):
            item = self.entry_list.item(idx)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                entry = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(entry, PlaylistEntry):
                    out.append(entry)
        return out

    def selected_container(self) -> str:
        return str(self.container_combo.currentData() or "mp4")

    def selected_subtitle_mode(self) -> str:
        return str(self.sub_combo.currentData() or "none")


class AuthAssistDialog(QDialog):
    """Compliant helper dialog inviting the user to log in / verify in Chrome and reuse cookies."""

    def __init__(self, url: str, error_msg: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._url = url
        self.use_chrome_retry: bool = False
        self.setWindowTitle("需要浏览器登录或人机验证")
        self.resize(540, 290)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        title = QLabel("目标站点要求登录态或人工安全验证")
        title.setObjectName("videoTitle")
        layout.addWidget(title)

        guide = QLabel(
            "1. 点击「用本机 Chrome 打开该网页」，在真实浏览器中手动登录或完成验证。\n"
            "2. 验证通过后回到这里，点击「启用 Chrome Cookies 并立即重试」即可复用登录态继续抓取。"
        )
        guide.setObjectName("sectionTitle")
        guide.setWordWrap(True)
        layout.addWidget(guide)

        first_line = (error_msg or "访问受限").strip().splitlines()[0]
        err_lbl = QLabel(f"原始返回：{first_line[:160]}")
        err_lbl.setObjectName("errorText")
        err_lbl.setWordWrap(True)
        layout.addWidget(err_lbl)

        layout.addStretch()

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        open_chrome_btn = QPushButton("用本机 Chrome 打开该网页")
        open_chrome_btn.setFixedHeight(CONTROL_HEIGHT)
        open_chrome_btn.clicked.connect(lambda: open_url_in_chrome(self._url))

        retry_btn = QPushButton("启用 Chrome Cookies 并重试")
        retry_btn.setObjectName("primaryButton")
        retry_btn.setFixedHeight(CONTROL_HEIGHT)
        retry_btn.clicked.connect(self._on_retry_with_chrome)

        close_btn = QPushButton("关闭")
        close_btn.setFixedHeight(CONTROL_HEIGHT)
        close_btn.clicked.connect(self.reject)

        btn_row.addWidget(open_chrome_btn)
        btn_row.addStretch()
        btn_row.addWidget(close_btn)
        btn_row.addWidget(retry_btn)
        layout.addLayout(btn_row)

    def _on_retry_with_chrome(self) -> None:
        self.use_chrome_retry = True
        self.accept()
