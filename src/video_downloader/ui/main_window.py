"""Main application window for MediaVault (Progressive Studio UX + Clean Sidebar)."""

from __future__ import annotations

import subprocess
import sys
import uuid
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QThread, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from video_downloader import __version__
from video_downloader.downloader import build_format_selector, has_curl_cffi, resolve_ffmpeg_path
from video_downloader.history import HistoryEntry, append_history, clear_history, load_history
from video_downloader.models import (
    AuthConfig,
    DownloadProgress,
    DownloadRequest,
    DownloadTask,
    ImageBatchProgress,
    ImageItem,
    ImageScanResult,
    NetworkConfig,
    VideoFormat,
    VideoInfo,
    format_bytes,
    format_duration,
)
from video_downloader.settings import AppSettings, load_settings, save_settings
from video_downloader.sniffer import find_system_chromium
from video_downloader.ui.icons import render_svg_icon
from video_downloader.ui.styles import THEMES, build_app_stylesheet, get_theme, resolve_ui_asset
from video_downloader.ui.widgets import CleanComboBox, DownloadTaskCard, EmptyStateWidget, PillStepper, ToggleSwitch
from video_downloader.workers import (
    DownloadWorker,
    ImageDownloadWorker,
    ImageScanWorker,
    ImageThumbBatchWorker,
    ParseWorker,
    ThumbnailWorker,
)

CONTROL_HEIGHT = 36


def reveal_in_finder(path_str: str) -> None:
    """Highlight a downloaded file or open a folder in macOS Finder."""
    target = Path(path_str).expanduser()
    if sys.platform == "darwin" and target.exists():
        subprocess.Popen(["open", "-R", str(target)])
        return
    folder = target if target.is_dir() else target.parent
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


def _make_placeholder_icon(label: str = "IMG", bg: str = "#1e293b", fg: str = "#94a3b8") -> QIcon:
    pixmap = QPixmap(116, 82)
    pixmap.fill(QColor(bg))
    painter = QPainter(pixmap)
    painter.setPen(QColor(fg))
    painter.drawRect(0, 0, 115, 81)
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, label)
    painter.end()
    return QIcon(pixmap)


def _make_swatch_icon(bg_hex: str, accent_hex: str) -> QIcon:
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


def _short_path(path_str: str, max_len: int = 38) -> str:
    home = str(Path.home())
    display = path_str.replace(home, "~", 1) if path_str.startswith(home) else path_str
    if len(display) <= max_len:
        return display
    return f"...{display[-(max_len - 3):]}"


class BatchQueueDialog(QDialog):
    """Dialog for pasting multiple video URLs to download sequentially."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("批量链接队列下载")
        self.resize(560, 340)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        hint = QLabel("每行粘贴一个视频/音频网页链接，将按当前输出格式与保存目录依次下载：")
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


class MainWindow(QMainWindow):
    """MediaVault main window with clean sidebar and progressive disclosure UX."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("MediaVault")
        self._settings: AppSettings = load_settings()
        self._current_theme_key: str = self._settings.theme
        self.resize(self._settings.window_width, self._settings.window_height)
        self.setMinimumSize(860, 660)

        icon_path = resolve_ui_asset("app_icon.png")
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))

        self._nav_buttons: list[tuple[QPushButton, str]] = []
        self._theme_chips: dict[str, QPushButton] = {}
        self._active_workers: set[QThread] = set()

        self._current_video: VideoInfo | None = None
        self._parse_worker: ParseWorker | None = None
        self._thumbnail_worker: ThumbnailWorker | None = None
        self._download_worker: DownloadWorker | None = None

        self._tasks: list[DownloadTask] = []
        self._task_by_id: dict[str, DownloadTask] = {}
        self._task_cards: dict[str, DownloadTaskCard] = {}
        self._active_task_id: str | None = None
        self._active_image_task_id: str | None = None
        self._dl_filter: str = "all"
        self._batch_session_ids: list[str] = []

        self._image_scan_result: ImageScanResult | None = None
        self._image_scan_gen: int = 0
        self._image_scan_worker: ImageScanWorker | None = None
        self._image_thumb_worker: ImageThumbBatchWorker | None = None
        self._image_download_worker: ImageDownloadWorker | None = None
        self._gallery_items_by_url: dict[str, QListWidgetItem] = {}
        self._thumb_cache: dict[str, QIcon] = {}
        self._raw_image_cache: OrderedDict[str, bytes] = OrderedDict()

        self._build_ui()
        self._apply_saved_settings()
        self._apply_theme(self._current_theme_key, persist=False)
        self._load_initial_history_into_tasks()
        self._check_environment()

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)

        root = QHBoxLayout(central)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(16)

        root.addWidget(self._build_sidebar())

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_video_page())
        self.stack.addWidget(self._build_image_page())
        self.stack.addWidget(self._build_history_page())
        self.stack.addWidget(self._build_settings_page())
        root.addWidget(self.stack, stretch=1)

        # Globally apply pointer cursor to all buttons.
        for btn in self.findChildren(QPushButton):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)

    def _build_sidebar(self) -> QFrame:
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(212)

        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(14, 18, 14, 16)
        layout.setSpacing(8)

        # Brand emblem
        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        icon_label = QLabel()
        icon_label.setFixedSize(38, 38)
        icon_path = resolve_ui_asset("app_icon.png")
        if icon_path.exists():
            pix = QPixmap(str(icon_path)).scaled(
                38, 38, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
            icon_label.setPixmap(pix)
        brand_row.addWidget(icon_label)

        brand_text = QVBoxLayout()
        brand_text.setSpacing(2)
        app_lbl = QLabel("MediaVault")
        app_lbl.setObjectName("appTitle")
        ver_lbl = QLabel(f"v{__version__}")
        ver_lbl.setObjectName("subtitle")
        brand_text.addWidget(app_lbl)
        brand_text.addWidget(ver_lbl)
        brand_row.addLayout(brand_text)
        layout.addLayout(brand_row)

        layout.addSpacing(14)

        # Core 3 workspaces
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        for idx, (label, icon_key) in enumerate(
            [
                ("视频抓取", "video"),
                ("图片嗅探", "image"),
                ("下载列表", "history"),
            ]
        ):
            btn = QPushButton(f"  {label}")
            btn.setObjectName("sidebarNav")
            btn.setCheckable(True)
            btn.setFixedHeight(40)
            btn.setIconSize(QSize(18, 18))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if idx == 0:
                btn.setChecked(True)
            self._nav_group.addButton(btn, idx)
            self._nav_buttons.append((btn, icon_key))
            layout.addWidget(btn)

        layout.addStretch()

        divider = QFrame()
        divider.setObjectName("divider")
        layout.addWidget(divider)
        layout.addSpacing(4)

        # Settings anchored cleanly at the bottom
        settings_btn = QPushButton("  设置")
        settings_btn.setObjectName("sidebarNav")
        settings_btn.setCheckable(True)
        settings_btn.setFixedHeight(40)
        settings_btn.setIconSize(QSize(18, 18))
        settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._nav_group.addButton(settings_btn, 3)
        self._nav_buttons.append((settings_btn, "settings"))
        layout.addWidget(settings_btn)

        self._nav_group.idClicked.connect(self._on_tab_changed)
        return sidebar

    def _on_tab_changed(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self._refresh_sidebar_icons()
        if index == 1 and not self.img_url_input.text().strip() and self.url_input.text().strip():
            self.img_url_input.setText(self.url_input.text().strip())
        elif index == 2:
            self._rebuild_download_list_view()

    def _refresh_sidebar_icons(self) -> None:
        theme = get_theme(self._current_theme_key)
        for btn, icon_key in self._nav_buttons:
            color = theme.accent if btn.isChecked() else theme.text_muted
            btn.setIcon(render_svg_icon(icon_key, size=18, color=color))

    def _apply_theme(self, theme_key: str, persist: bool = True) -> None:
        theme = get_theme(theme_key)
        self._current_theme_key = theme.key

        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_app_stylesheet(theme.key))

        chip = self._theme_chips.get(theme.key)
        if chip is not None:
            chip.setChecked(True)

        self._refresh_sidebar_icons()
        self.video_empty.apply_theme(theme)
        self.img_filter_icons_cb.apply_theme(theme)
        self.dynamic_sniffer_cb.apply_theme(theme)
        self.gallery_empty.apply_theme(theme)
        self.history_empty.apply_theme(theme)

        if persist:
            self._persist_current_settings()

    @staticmethod
    def _build_page_header(title: str, subtitle: str) -> QVBoxLayout:
        col = QVBoxLayout()
        col.setSpacing(2)
        t = QLabel(title)
        t.setObjectName("pageTitle")
        s = QLabel(subtitle)
        s.setObjectName("subtitle")
        col.addWidget(t)
        col.addWidget(s)
        return col

    def _create_card(self, fixed_v: bool = True) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        if fixed_v:
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        return card

    # ------------------------------------------------------------------
    # Page 1: Progressive Video Workspace
    # ------------------------------------------------------------------
    def _build_video_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        # 1. Hero URL Bar
        hero_bar = QFrame()
        hero_bar.setObjectName("heroBar")
        hero_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        hero_layout = QHBoxLayout(hero_bar)
        hero_layout.setContentsMargins(14, 12, 14, 12)
        hero_layout.setSpacing(10)

        self.url_input = QLineEdit()
        self.url_input.setFixedHeight(42)
        self.url_input.setPlaceholderText("粘贴任意视频或音频网页链接，按回车立即解析...")
        self.url_input.returnPressed.connect(self._on_parse_clicked)

        self.paste_btn = QPushButton("粘贴")
        self.paste_btn.setFixedHeight(42)
        self.paste_btn.setMinimumWidth(68)
        self.paste_btn.clicked.connect(self._on_paste_clicked)

        self.parse_btn = QPushButton("解析链接")
        self.parse_btn.setObjectName("primaryButton")
        self.parse_btn.setFixedHeight(42)
        self.parse_btn.setMinimumWidth(104)
        self.parse_btn.clicked.connect(self._on_parse_clicked)

        hero_layout.addWidget(self.url_input, stretch=1)
        hero_layout.addWidget(self.paste_btn)
        hero_layout.addWidget(self.parse_btn)
        layout.addWidget(hero_bar)

        # 2. Central Progressive Stage (Welcome Empty State <-> Unified Parsed Media Card)
        self.video_stage_stack = QStackedWidget()

        # State 0: Clean Welcome / Ready Stage
        welcome_card = self._create_card(fixed_v=False)
        w_layout = QVBoxLayout(welcome_card)
        w_layout.setContentsMargins(28, 28, 28, 28)
        w_layout.setSpacing(16)
        w_layout.addStretch()

        self.video_empty = EmptyStateWidget(
            "empty_video",
            "准备好抓取你的下一个视频",
            "粘贴 B站、YouTube、常见公开视频站或网盘分享页链接即可解析\n支持最高画质无损合并与音频提取",
        )
        w_layout.addWidget(self.video_empty)

        welcome_btn_row = QHBoxLayout()
        welcome_btn_row.addStretch()
        self.batch_btn_welcome = QPushButton("批量粘贴多条链接...")
        self.batch_btn_welcome.setFixedHeight(36)
        self.batch_btn_welcome.clicked.connect(self._on_batch_queue_clicked)
        welcome_btn_row.addWidget(self.batch_btn_welcome)
        welcome_btn_row.addStretch()
        w_layout.addLayout(welcome_btn_row)
        w_layout.addStretch()

        self.video_stage_stack.addWidget(welcome_card)

        # State 1: Unified Parsed / Active Media Studio Card
        studio_wrapper = QWidget()
        sw_layout = QVBoxLayout(studio_wrapper)
        sw_layout.setContentsMargins(0, 0, 0, 0)
        sw_layout.setSpacing(12)

        media_card = self._create_card(fixed_v=True)
        m_layout = QVBoxLayout(media_card)
        m_layout.setContentsMargins(20, 20, 20, 20)
        m_layout.setSpacing(16)

        # Top: Thumbnail + Metadata
        top_meta = QHBoxLayout()
        top_meta.setSpacing(16)

        self.thumbnail_label = QLabel("暂无封面")
        self.thumbnail_label.setObjectName("thumbnailBox")
        self.thumbnail_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumbnail_label.setFixedSize(224, 126)
        top_meta.addWidget(self.thumbnail_label)

        meta_col = QVBoxLayout()
        meta_col.setSpacing(10)
        self.video_title_label = QLabel("正在解析...")
        self.video_title_label.setObjectName("videoTitle")
        self.video_title_label.setWordWrap(True)

        pill_row = QHBoxLayout()
        pill_row.setSpacing(8)
        self.source_pill = QLabel("来源：-")
        self.source_pill.setObjectName("badgePill")
        self.uploader_pill = QLabel("作者：-")
        self.uploader_pill.setObjectName("badgePill")
        self.duration_pill = QLabel("时长：-")
        self.duration_pill.setObjectName("badgePill")
        self.formats_pill = QLabel("可选流：-")
        self.formats_pill.setObjectName("badgePill")
        for p in (self.source_pill, self.uploader_pill, self.duration_pill, self.formats_pill):
            pill_row.addWidget(p)
        pill_row.addStretch()

        meta_col.addWidget(self.video_title_label)
        meta_col.addLayout(pill_row)
        meta_col.addStretch()
        top_meta.addLayout(meta_col, stretch=1)
        m_layout.addLayout(top_meta)

        div1 = QFrame()
        div1.setObjectName("divider")
        m_layout.addWidget(div1)

        # Middle: Side-by-side 2-column Quality & Output Format
        sel_grid = QGridLayout()
        sel_grid.setHorizontalSpacing(14)
        sel_grid.setVerticalSpacing(6)

        q_lbl = QLabel("清晰度 / 视频流")
        q_lbl.setObjectName("sectionTitle")
        self.quality_combo = CleanComboBox()
        self.quality_combo.setFixedHeight(CONTROL_HEIGHT)
        self.quality_combo.addItem("自动选择最佳画质（推荐）", userData=None)

        f_lbl = QLabel("输出格式")
        f_lbl.setObjectName("sectionTitle")
        self.container_combo = CleanComboBox()
        self.container_combo.setFixedHeight(CONTROL_HEIGHT)
        self.container_combo.addItem("MP4（兼容性最好）", userData="mp4")
        self.container_combo.addItem("MKV（无损封装）", userData="mkv")
        self.container_combo.addItem("WebM", userData="webm")
        self.container_combo.addItem("仅提取音频 MP3（320kbps）", userData="mp3")
        self.container_combo.addItem("仅提取音频 M4A", userData="m4a")
        self.container_combo.addItem("保持原格式 (Auto)", userData="auto")

        sel_grid.addWidget(q_lbl, 0, 0)
        sel_grid.addWidget(f_lbl, 0, 1)
        sel_grid.addWidget(self.quality_combo, 1, 0)
        sel_grid.addWidget(self.container_combo, 1, 1)
        sel_grid.setColumnStretch(0, 3)
        sel_grid.setColumnStretch(1, 2)
        m_layout.addLayout(sel_grid)

        div2 = QFrame()
        div2.setObjectName("divider")
        m_layout.addWidget(div2)

        # Bottom: Progress + Primary CTA inside the same unified card
        status_row = QHBoxLayout()
        self.status_label = QLabel("准备就绪")
        self.status_label.setObjectName("sectionTitle")
        self.stats_label = QLabel("")
        self.stats_label.setObjectName("metaText")
        status_row.addWidget(self.status_label)
        status_row.addStretch()
        status_row.addWidget(self.stats_label)
        m_layout.addLayout(status_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(10)
        m_layout.addWidget(self.progress_bar)

        action_row = QHBoxLayout()
        action_row.setSpacing(10)
        self.reset_stage_btn = QPushButton("清空")
        self.reset_stage_btn.setFixedHeight(CONTROL_HEIGHT)
        self.reset_stage_btn.clicked.connect(self._on_reset_video_stage)

        self.batch_btn = QPushButton("批量队列...")
        self.batch_btn.setFixedHeight(CONTROL_HEIGHT)
        self.batch_btn.clicked.connect(self._on_batch_queue_clicked)

        action_row.addWidget(self.reset_stage_btn)
        action_row.addWidget(self.batch_btn)

        self.goto_downloads_btn = QPushButton("查看下载列表 →")
        self.goto_downloads_btn.setObjectName("ghostButton")
        self.goto_downloads_btn.setFixedHeight(CONTROL_HEIGHT)
        self.goto_downloads_btn.clicked.connect(lambda: self._switch_to_tab(2))
        action_row.addWidget(self.goto_downloads_btn)
        action_row.addStretch()

        self.cancel_btn = QPushButton("取消下载")
        self.cancel_btn.setObjectName("dangerButton")
        self.cancel_btn.setFixedHeight(CONTROL_HEIGHT)
        self.cancel_btn.setMinimumWidth(92)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._on_cancel_clicked)

        self.download_btn = QPushButton("开始下载")
        self.download_btn.setObjectName("primaryButton")
        self.download_btn.setFixedHeight(CONTROL_HEIGHT)
        self.download_btn.setMinimumWidth(136)
        self.download_btn.clicked.connect(self._on_download_clicked)

        action_row.addWidget(self.cancel_btn)
        action_row.addWidget(self.download_btn)
        m_layout.addLayout(action_row)

        sw_layout.addWidget(media_card)
        sw_layout.addStretch()
        self.video_stage_stack.addWidget(studio_wrapper)
        layout.addWidget(self.video_stage_stack, stretch=1)

        # Collapsible log drawer (hidden by default, capped at 400 lines)
        self.log_output = QPlainTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.setMaximumBlockCount(400)
        self.log_output.setMaximumHeight(110)
        self.log_output.setPlaceholderText("运行日志...")
        self.log_output.setVisible(False)
        layout.addWidget(self.log_output)

        # 3. Clean Compact Footer Bar (Save Folder + Open + Log Drawer Toggle)
        footer = QFrame()
        footer.setObjectName("footerBar")
        footer.setFixedHeight(44)
        f_layout = QHBoxLayout(footer)
        f_layout.setContentsMargins(14, 0, 14, 0)
        f_layout.setSpacing(10)

        self.footer_dir_label = QLabel("保存至：~/Downloads")
        self.footer_dir_label.setObjectName("metaText")

        change_dir_btn = QPushButton("更改目录")
        change_dir_btn.setObjectName("ghostButton")
        change_dir_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        change_dir_btn.clicked.connect(self._on_browse_dir)

        open_dir_btn = QPushButton("打开目录")
        open_dir_btn.setObjectName("ghostButton")
        open_dir_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_dir_btn.clicked.connect(self._on_open_dir)

        self.toggle_log_btn = QPushButton("运行日志 ▾")
        self.toggle_log_btn.setObjectName("ghostButton")
        self.toggle_log_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_log_btn.clicked.connect(self._on_toggle_log_drawer)

        f_layout.addWidget(self.footer_dir_label)
        f_layout.addWidget(change_dir_btn)
        f_layout.addWidget(open_dir_btn)
        f_layout.addStretch()
        f_layout.addWidget(self.toggle_log_btn)
        layout.addWidget(footer)

        return page

    def _on_reset_video_stage(self) -> None:
        self._current_video = None
        self.url_input.clear()
        self.video_stage_stack.setCurrentIndex(0)

    def _on_toggle_log_drawer(self) -> None:
        show = not self.log_output.isVisible()
        self.log_output.setVisible(show)
        self.toggle_log_btn.setText("收起日志 ▴" if show else "运行日志 ▾")

    # ------------------------------------------------------------------
    # Page 2: Image Discovery & Batch Save
    # ------------------------------------------------------------------
    def _build_image_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        hero_bar = QFrame()
        hero_bar.setObjectName("heroBar")
        hero_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout(hero_bar)
        row.setContentsMargins(14, 12, 14, 12)
        row.setSpacing(10)

        self.img_url_input = QLineEdit()
        self.img_url_input.setFixedHeight(42)
        self.img_url_input.setPlaceholderText("粘贴任意包含图片的网页 URL（自动解析高清 srcset、懒加载及原图）...")
        self.img_url_input.returnPressed.connect(self._on_scan_images_clicked)

        self.img_paste_btn = QPushButton("粘贴")
        self.img_paste_btn.setFixedHeight(42)
        self.img_paste_btn.setMinimumWidth(68)
        self.img_paste_btn.clicked.connect(self._on_img_paste_clicked)

        self.img_scan_btn = QPushButton("检索图片")
        self.img_scan_btn.setObjectName("primaryButton")
        self.img_scan_btn.setFixedHeight(42)
        self.img_scan_btn.setMinimumWidth(104)
        self.img_scan_btn.clicked.connect(self._on_scan_images_clicked)

        row.addWidget(self.img_url_input, stretch=1)
        row.addWidget(self.img_paste_btn)
        row.addWidget(self.img_scan_btn)
        layout.addWidget(hero_bar)

        filter_bar = QWidget()
        filter_layout = QHBoxLayout(filter_bar)
        filter_layout.setContentsMargins(2, 2, 2, 2)
        filter_layout.setSpacing(10)

        self.img_ext_combo = CleanComboBox()
        self.img_ext_combo.setFixedHeight(34)
        self.img_ext_combo.setMinimumWidth(118)
        self.img_ext_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        for text, data in (
            ("全部格式", "all"),
            ("JPG", "jpg"),
            ("PNG", "png"),
            ("WebP", "webp"),
            ("GIF", "gif"),
            ("SVG", "svg"),
        ):
            self.img_ext_combo.addItem(text, userData=data)
        self.img_ext_combo.currentIndexChanged.connect(self._refresh_image_gallery)

        self.img_size_combo = CleanComboBox()
        self.img_size_combo.setFixedHeight(34)
        self.img_size_combo.setMinimumWidth(126)
        self.img_size_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        for text, min_px in (
            ("全部尺寸", 0),
            ("≥ 300px", 300),
            ("≥ 500px", 500),
            ("≥ 800px", 800),
            ("≥ 1200px", 1200),
        ):
            self.img_size_combo.addItem(text, userData=min_px)
        self.img_size_combo.currentIndexChanged.connect(self._refresh_image_gallery)

        self.img_filter_icons_cb = ToggleSwitch("过滤小图标", checked=True)
        self.img_filter_icons_cb.toggled.connect(self._refresh_image_gallery)

        self.img_select_all_btn = QPushButton("全选")
        self.img_select_all_btn.setFixedHeight(32)
        self.img_select_all_btn.clicked.connect(self._on_img_select_all)

        self.img_clear_sel_btn = QPushButton("取消全选")
        self.img_clear_sel_btn.setFixedHeight(32)
        self.img_clear_sel_btn.clicked.connect(self._on_img_clear_selection)

        self.img_count_pill = QLabel("已选 0 / 共 0 张")
        self.img_count_pill.setObjectName("badgePill")

        filter_layout.addWidget(self.img_ext_combo)
        filter_layout.addWidget(self.img_size_combo)
        filter_layout.addWidget(self.img_filter_icons_cb)
        filter_layout.addStretch()
        filter_layout.addWidget(self.img_count_pill)
        filter_layout.addWidget(self.img_select_all_btn)
        filter_layout.addWidget(self.img_clear_sel_btn)
        layout.addWidget(filter_bar)

        gallery_card = self._create_card(fixed_v=False)
        g_layout = QVBoxLayout(gallery_card)
        g_layout.setContentsMargins(10, 10, 10, 10)

        self.gallery_stack = QStackedWidget()
        self.gallery_empty = EmptyStateWidget(
            "empty_gallery",
            "尚未检索网页图片",
            "粘贴网页链接并点击「检索图片」，即可在此预览缩略图并批量保存原图\n双击任意缩略图可查看大图预览",
        )
        self.image_gallery = QListWidget()
        self.image_gallery.setObjectName("imageGallery")
        self.image_gallery.setViewMode(QListWidget.ViewMode.IconMode)
        self.image_gallery.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.image_gallery.setMovement(QListWidget.Movement.Static)
        self.image_gallery.setIconSize(QSize(116, 82))
        self.image_gallery.setGridSize(QSize(148, 132))
        self.image_gallery.setWordWrap(True)
        self.image_gallery.setUniformItemSizes(True)
        self.image_gallery.itemChanged.connect(self._update_image_count_pill)
        self.image_gallery.itemDoubleClicked.connect(self._on_gallery_item_double_clicked)

        self.gallery_stack.addWidget(self.gallery_empty)
        self.gallery_stack.addWidget(self.image_gallery)
        g_layout.addWidget(self.gallery_stack)
        layout.addWidget(gallery_card, stretch=1)

        dl_card = self._create_card()
        dl_layout = QVBoxLayout(dl_card)
        dl_layout.setContentsMargins(16, 12, 16, 12)
        dl_layout.setSpacing(8)

        status_row = QHBoxLayout()
        self.img_status_label = QLabel("准备就绪")
        self.img_status_label.setObjectName("sectionTitle")
        self.img_stats_label = QLabel("")
        self.img_stats_label.setObjectName("metaText")
        status_row.addWidget(self.img_status_label)
        status_row.addStretch()
        status_row.addWidget(self.img_stats_label)

        self.img_progress_bar = QProgressBar()
        self.img_progress_bar.setRange(0, 100)
        self.img_progress_bar.setValue(0)
        self.img_progress_bar.setTextVisible(False)
        self.img_progress_bar.setFixedHeight(10)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        save_hint = QLabel("将按网页标题自动创建子文件夹保存至当前保存目录")
        save_hint.setObjectName("subtitle")
        btn_row.addWidget(save_hint)
        btn_row.addStretch()

        self.img_cancel_btn = QPushButton("取消")
        self.img_cancel_btn.setObjectName("dangerButton")
        self.img_cancel_btn.setFixedHeight(CONTROL_HEIGHT)
        self.img_cancel_btn.setMinimumWidth(84)
        self.img_cancel_btn.setEnabled(False)
        self.img_cancel_btn.clicked.connect(self._on_img_cancel_clicked)

        self.img_save_btn = QPushButton("批量保存选中图片")
        self.img_save_btn.setObjectName("primaryButton")
        self.img_save_btn.setFixedHeight(CONTROL_HEIGHT)
        self.img_save_btn.setMinimumWidth(148)
        self.img_save_btn.setEnabled(False)
        self.img_save_btn.clicked.connect(self._on_save_images_clicked)

        btn_row.addWidget(self.img_cancel_btn)
        btn_row.addWidget(self.img_save_btn)

        dl_layout.addLayout(status_row)
        dl_layout.addWidget(self.img_progress_bar)
        dl_layout.addLayout(btn_row)
        layout.addWidget(dl_card)

        return page

    # ------------------------------------------------------------------
    # Page 3: Unified Live Download List (Active, Queued, Done, Failed)
    # ------------------------------------------------------------------
    def _build_history_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        top_bar = QWidget()
        top_row = QHBoxLayout(top_bar)
        top_row.setContentsMargins(2, 2, 2, 2)
        top_row.setSpacing(8)

        self._dl_filter_group = QButtonGroup(self)
        self._dl_filter_group.setExclusive(True)
        for key, label in (
            ("all", "全部"),
            ("active", "进行中"),
            ("done", "已完成"),
            ("failed", "失败"),
        ):
            chip = QPushButton(label)
            chip.setObjectName("themeChip")
            chip.setCheckable(True)
            chip.setFixedHeight(30)
            chip.setMinimumWidth(64)
            if key == "all":
                chip.setChecked(True)
            chip.clicked.connect(lambda _c=False, k=key: self._set_download_filter(k))
            self._dl_filter_group.addButton(chip)
            top_row.addWidget(chip)

        top_row.addStretch()

        self.retry_failed_btn = QPushButton("重试全部失败")
        self.retry_failed_btn.setFixedHeight(30)
        self.retry_failed_btn.clicked.connect(self._on_retry_all_failed)

        self.clear_history_btn = QPushButton("清空已完成")
        self.clear_history_btn.setObjectName("dangerButton")
        self.clear_history_btn.setFixedHeight(30)
        self.clear_history_btn.clicked.connect(self._on_clear_completed_tasks)

        top_row.addWidget(self.retry_failed_btn)
        top_row.addWidget(self.clear_history_btn)
        layout.addWidget(top_bar)

        self.history_stack = QStackedWidget()
        empty_card = self._create_card(fixed_v=False)
        ec_layout = QVBoxLayout(empty_card)
        self.history_empty = EmptyStateWidget(
            "empty_history",
            "下载列表为空",
            "开始视频、音频或图片下载后，这里会实时展示进度、队列状态与失败原因",
        )
        ec_layout.addWidget(self.history_empty)

        self.dl_scroll = QScrollArea()
        self.dl_scroll.setWidgetResizable(True)
        self.dl_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.dl_scroll.setStyleSheet("QScrollArea { background: transparent; }")

        self.dl_list_container = QWidget()
        self.dl_list_container.setObjectName("scrollContent")
        self.dl_list_container.setStyleSheet("QWidget#scrollContent { background: transparent; }")
        self.dl_list_layout = QVBoxLayout(self.dl_list_container)
        self.dl_list_layout.setContentsMargins(0, 0, 4, 0)
        self.dl_list_layout.setSpacing(10)
        self.dl_list_layout.addStretch()
        self.dl_scroll.setWidget(self.dl_list_container)

        self.history_stack.addWidget(empty_card)
        self.history_stack.addWidget(self.dl_scroll)
        layout.addWidget(self.history_stack, stretch=1)

        return page

    def _switch_to_tab(self, index: int) -> None:
        btn = self._nav_group.button(index)
        if btn is not None:
            btn.setChecked(True)
        self._on_tab_changed(index)

    def _load_initial_history_into_tasks(self) -> None:
        for entry in load_history():
            task = DownloadTask(
                task_id=f"hist_{uuid.uuid4().hex[:8]}",
                title=entry.title,
                url=entry.url,
                media_type=entry.media_type,
                status="done",
                percent=100.0,
                filepath=entry.filepath,
                timestamp=entry.timestamp,
            )
            self._tasks.append(task)
            self._task_by_id[task.task_id] = task
        self._update_sidebar_download_badge()
        self._rebuild_download_list_view()

    def _update_sidebar_download_badge(self) -> None:
        active_cnt = sum(1 for t in self._tasks if t.status in {"downloading", "queued"})
        dl_btn = self._nav_group.button(2)
        if dl_btn is not None:
            dl_btn.setText(f"  下载列表 ({active_cnt})" if active_cnt > 0 else "  下载列表")

    def _set_download_filter(self, filter_key: str) -> None:
        self._dl_filter = filter_key
        self._rebuild_download_list_view()

    def _task_matches_filter(self, task: DownloadTask) -> bool:
        if self._dl_filter == "active":
            return task.status in {"downloading", "queued"}
        if self._dl_filter == "done":
            return task.status == "done"
        if self._dl_filter == "failed":
            return task.status in {"failed", "cancelled"}
        return True

    def _create_task_card(self, task: DownloadTask) -> DownloadTaskCard:
        card = DownloadTaskCard(task)
        card.cancel_requested.connect(self._on_task_cancel_requested)
        card.retry_requested.connect(self._on_task_retry_requested)
        card.reveal_requested.connect(self._on_task_reveal_requested)
        card.remove_requested.connect(self._on_task_remove_requested)
        card.details_requested.connect(self._on_task_details_requested)
        return card

    def _rebuild_download_list_view(self) -> None:
        self._task_cards.clear()
        while self.dl_list_layout.count() > 1:
            item = self.dl_list_layout.takeAt(0)
            w = item.widget() if item else None
            if w is not None:
                w.deleteLater()

        visible_tasks = [t for t in self._tasks if self._task_matches_filter(t)]
        for task in visible_tasks:
            card = self._create_task_card(task)
            self._task_cards[task.task_id] = card
            self.dl_list_layout.insertWidget(self.dl_list_layout.count() - 1, card)

        self.history_stack.setCurrentIndex(1 if visible_tasks else 0)
        has_failed = any(t.status == "failed" and t.request is not None for t in self._tasks)
        self.retry_failed_btn.setEnabled(has_failed)

    def _add_task(self, task: DownloadTask) -> None:
        self._tasks.insert(0, task)
        self._task_by_id[task.task_id] = task
        self._update_sidebar_download_badge()
        self._rebuild_download_list_view()

    def _refresh_single_task_card(self, task_id: str) -> None:
        task = self._task_by_id.get(task_id)
        if not task:
            return
        self._update_sidebar_download_badge()
        card = self._task_cards.get(task_id)
        if card is not None:
            card.update_task(task)
        elif self._task_matches_filter(task):
            self._rebuild_download_list_view()
        has_failed = any(t.status == "failed" and t.request is not None for t in self._tasks)
        self.retry_failed_btn.setEnabled(has_failed)

    def _on_task_cancel_requested(self, task_id: str) -> None:
        if task_id == self._active_task_id and self._download_worker and self._download_worker.isRunning():
            self._download_worker.cancel()
        elif task_id == self._active_image_task_id and self._image_download_worker and self._image_download_worker.isRunning():
            self._image_download_worker.cancel()

    def _on_task_retry_requested(self, task_id: str) -> None:
        task = self._task_by_id.get(task_id)
        if not task or task.request is None:
            return
        task.status = "queued"
        task.percent = 0.0
        task.error_message = ""
        task.stats_text = "等待重新下载..."
        self._refresh_single_task_card(task_id)
        self._pump_download_queue()

    def _on_retry_all_failed(self) -> None:
        retried = 0
        for task in self._tasks:
            if task.status == "failed" and task.request is not None:
                task.status = "queued"
                task.percent = 0.0
                task.error_message = ""
                task.stats_text = "等待重新下载..."
                retried += 1
        if retried > 0:
            self._rebuild_download_list_view()
            self._pump_download_queue()

    def _on_task_reveal_requested(self, task_id: str) -> None:
        task = self._task_by_id.get(task_id)
        if not task or not task.filepath:
            return
        if Path(task.filepath).exists():
            reveal_in_finder(task.filepath)
        else:
            QMessageBox.information(self, "提示", "该文件或文件夹已移动或被删除。")

    def _on_task_remove_requested(self, task_id: str) -> None:
        task = self._task_by_id.get(task_id)
        if not task or task.status == "downloading":
            return
        self._tasks = [t for t in self._tasks if t.task_id != task_id]
        self._task_by_id.pop(task_id, None)
        self._update_sidebar_download_badge()
        self._rebuild_download_list_view()

    def _on_task_details_requested(self, task_id: str) -> None:
        task = self._task_by_id.get(task_id)
        if not task:
            return
        msg = (
            f"任务：{task.title}\n"
            f"链接：{task.url}\n\n"
            f"失败原因：\n{self._format_user_error(task.error_message or '未知错误')}"
        )
        QMessageBox.warning(self, "下载失败详情", msg)

    def _on_clear_completed_tasks(self) -> None:
        self._tasks = [t for t in self._tasks if t.status in {"downloading", "queued"}]
        self._task_by_id = {t.task_id: t for t in self._tasks}
        clear_history()
        self._update_sidebar_download_badge()
        self._rebuild_download_list_view()

    # ------------------------------------------------------------------
    # Page 4: Settings (Appearance + Storage + Network & Auth)
    # ------------------------------------------------------------------
    def _build_settings_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; }")

        container = QWidget()
        container.setObjectName("scrollContent")
        container.setStyleSheet("QWidget#scrollContent { background: transparent; }")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(14)

        layout.addLayout(self._build_page_header("设置", "自定义外观主题、默认保存目录、登录态与网络代理"))

        # Card 1: Appearance / Theme Switcher (moved cleanly inside Settings!)
        theme_card = self._create_card()
        t_layout = QVBoxLayout(theme_card)
        t_layout.setContentsMargins(18, 16, 18, 16)
        t_layout.setSpacing(10)

        t_title = QLabel("外观与主题风格")
        t_title.setObjectName("sectionTitle")
        t_layout.addWidget(t_title)

        self._theme_group = QButtonGroup(self)
        self._theme_group.setExclusive(True)
        theme_row = QHBoxLayout()
        theme_row.setSpacing(10)
        theme_descs = {
            "obsidian": "暗夜流光 · 深邃影音工作台",
            "frosted": "苹果极简 · 清爽磨砂浅色",
            "warm_film": "暖纸胶片 · 复古手账美学",
        }
        for key in ("obsidian", "frosted", "warm_film"):
            palette = THEMES[key]
            chip = QPushButton(f" {theme_descs[key]}")
            chip.setObjectName("themeChip")
            chip.setIcon(_make_swatch_icon(palette.bg, palette.accent))
            chip.setIconSize(QSize(18, 18))
            chip.setCheckable(True)
            chip.setFixedHeight(42)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda _checked=False, k=key: self._apply_theme(k, persist=True))
            self._theme_group.addButton(chip)
            self._theme_chips[key] = chip
            theme_row.addWidget(chip, stretch=1)
        t_layout.addLayout(theme_row)
        layout.addWidget(theme_card)

        # Card 2: Storage & Engine
        storage_card = self._create_card()
        s_grid = QGridLayout(storage_card)
        s_grid.setContentsMargins(18, 16, 18, 16)
        s_grid.setHorizontalSpacing(14)
        s_grid.setVerticalSpacing(14)

        dir_label = QLabel("默认保存目录")
        dir_label.setObjectName("sectionTitle")
        dir_label.setMinimumWidth(112)
        self.output_dir_input = QLineEdit(str(Path.home() / "Downloads"))
        self.output_dir_input.setFixedHeight(CONTROL_HEIGHT)
        self.output_dir_input.textChanged.connect(self._sync_footer_dir_label)

        self.browse_btn = QPushButton("选择目录")
        self.browse_btn.setFixedHeight(CONTROL_HEIGHT)
        self.browse_btn.setMinimumWidth(88)
        self.browse_btn.clicked.connect(self._on_browse_dir)

        self.open_dir_btn = QPushButton("打开目录")
        self.open_dir_btn.setFixedHeight(CONTROL_HEIGHT)
        self.open_dir_btn.setMinimumWidth(88)
        self.open_dir_btn.clicked.connect(self._on_open_dir)

        conc_label = QLabel("并发下载线程数")
        conc_label.setObjectName("sectionTitle")
        self.concurrency_stepper = PillStepper(minimum=1, maximum=16, value=6, suffix=" 线程")
        conc_hint = QLabel("同时作用于视频分片加速与批量图片保存（建议 4~8 线程）")
        conc_hint.setObjectName("subtitle")
        conc_hint.setWordWrap(True)

        sniffer_label = QLabel("动态页面嗅探")
        sniffer_label.setObjectName("sectionTitle")
        self.dynamic_sniffer_cb = ToggleSwitch(
            "遇到 JS 动态渲染网页时，通过轻量 CDP 调用本机 Chrome 嗅探媒体流与懒加载图片",
            checked=True,
        )

        s_grid.addWidget(dir_label, 0, 0)
        s_grid.addWidget(self.output_dir_input, 0, 1)
        s_grid.addWidget(self.browse_btn, 0, 2)
        s_grid.addWidget(self.open_dir_btn, 0, 3)

        s_grid.addWidget(conc_label, 1, 0)
        conc_row = QHBoxLayout()
        conc_row.setSpacing(12)
        conc_row.addWidget(self.concurrency_stepper)
        conc_row.addWidget(conc_hint, stretch=1)
        s_grid.addLayout(conc_row, 1, 1, 1, 3)

        s_grid.addWidget(sniffer_label, 2, 0)
        s_grid.addWidget(self.dynamic_sniffer_cb, 2, 1, 1, 3)
        s_grid.setColumnStretch(1, 1)
        layout.addWidget(storage_card)

        # Card 3: Network & Auth
        net_card = self._create_card()
        grid = QGridLayout(net_card)
        grid.setContentsMargins(18, 16, 18, 16)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(14)

        auth_label = QLabel("登录态 (Cookies)")
        auth_label.setObjectName("sectionTitle")
        auth_label.setMinimumWidth(112)
        self.auth_combo = CleanComboBox()
        self.auth_combo.setFixedHeight(CONTROL_HEIGHT)
        self.auth_combo.addItem("不使用 Cookies（公开访问）", userData=("none", ""))
        self.auth_combo.addItem("从 Chrome 读取 Cookies（YouTube / 高画质推荐）", userData=("browser", "chrome"))
        self.auth_combo.addItem("从 Safari 读取 Cookies", userData=("browser", "safari"))
        self.auth_combo.addItem("从 Edge 读取 Cookies", userData=("browser", "edge"))
        self.auth_combo.addItem("从 Firefox 读取 Cookies", userData=("browser", "firefox"))
        self.auth_combo.addItem("从 Brave 读取 Cookies", userData=("browser", "brave"))
        self.auth_combo.addItem("使用本地 cookies.txt 文件", userData=("file", ""))
        self.auth_combo.currentIndexChanged.connect(self._on_auth_mode_changed)

        self.cookie_file_label = QLabel("Cookies 文件")
        self.cookie_file_label.setObjectName("sectionTitle")
        self.cookie_file_input = QLineEdit()
        self.cookie_file_input.setFixedHeight(CONTROL_HEIGHT)
        self.cookie_file_input.setPlaceholderText("选择导出的 Netscape 格式 cookies.txt 文件")
        self.cookie_browse_btn = QPushButton("选择文件")
        self.cookie_browse_btn.setFixedHeight(CONTROL_HEIGHT)
        self.cookie_browse_btn.setMinimumWidth(92)
        self.cookie_browse_btn.clicked.connect(self._on_browse_cookie_file)

        proxy_label = QLabel("代理地址")
        proxy_label.setObjectName("sectionTitle")
        self.proxy_input = QLineEdit()
        self.proxy_input.setFixedHeight(CONTROL_HEIGHT)
        self.proxy_input.setPlaceholderText("留空默认跟随系统代理（如 http://127.0.0.1:7890 或 socks5://127.0.0.1:7890）")

        env_label = QLabel("运行环境")
        env_label.setObjectName("sectionTitle")
        pills_row = QHBoxLayout()
        pills_row.setSpacing(8)
        self.env_ffmpeg_pill = QLabel("ffmpeg：检测中...")
        self.env_cffi_pill = QLabel("curl_cffi：检测中...")
        self.env_chrome_pill = QLabel("轻量 CDP Chrome：检测中...")
        pills_row.addWidget(self.env_ffmpeg_pill)
        pills_row.addWidget(self.env_cffi_pill)
        pills_row.addWidget(self.env_chrome_pill)
        pills_row.addStretch()

        grid.addWidget(auth_label, 0, 0)
        grid.addWidget(self.auth_combo, 0, 1, 1, 2)

        grid.addWidget(self.cookie_file_label, 1, 0)
        grid.addWidget(self.cookie_file_input, 1, 1)
        grid.addWidget(self.cookie_browse_btn, 1, 2)

        grid.addWidget(proxy_label, 2, 0)
        grid.addWidget(self.proxy_input, 2, 1, 1, 2)

        grid.addWidget(env_label, 3, 0)
        grid.addLayout(pills_row, 3, 1, 1, 2)
        grid.setColumnStretch(1, 1)
        layout.addWidget(net_card)

        save_row = QHBoxLayout()
        save_row.addStretch()
        save_btn = QPushButton("保存设置")
        save_btn.setObjectName("primaryButton")
        save_btn.setFixedHeight(CONTROL_HEIGHT)
        save_btn.setMinimumWidth(116)
        save_btn.clicked.connect(self._on_save_settings_clicked)
        save_row.addWidget(save_btn)
        layout.addLayout(save_row)
        layout.addStretch()

        self._update_cookie_file_row_visibility()
        scroll.setWidget(container)
        return scroll

    def _sync_footer_dir_label(self) -> None:
        raw = self.output_dir_input.text().strip() or str(Path.home() / "Downloads")
        self.footer_dir_label.setText(f"保存至：{_short_path(raw)}")

    # ------------------------------------------------------------------
    # Settings & Environment
    # ------------------------------------------------------------------
    def _apply_saved_settings(self) -> None:
        self.output_dir_input.setText(self._settings.output_dir)
        self._sync_footer_dir_label()
        self.proxy_input.setText(self._settings.proxy)
        self.cookie_file_input.setText(self._settings.cookie_file)
        self.concurrency_stepper.setValue(self._settings.concurrent_fragments)
        self.dynamic_sniffer_cb.setChecked(self._settings.enable_dynamic_sniffer)

        for idx in range(self.container_combo.count()):
            if self.container_combo.itemData(idx) == self._settings.container:
                self.container_combo.setCurrentIndex(idx)
                break

        target_auth = (self._settings.auth_mode, self._settings.auth_browser)
        for idx in range(self.auth_combo.count()):
            if self.auth_combo.itemData(idx) == target_auth:
                self.auth_combo.setCurrentIndex(idx)
                break
        self._update_cookie_file_row_visibility()

    def _persist_current_settings(self) -> None:
        mode, browser = self.auth_combo.currentData() or ("none", "")
        self._settings = AppSettings(
            output_dir=self.output_dir_input.text().strip() or str(Path.home() / "Downloads"),
            container=str(self.container_combo.currentData() or "mp4"),
            auth_mode=mode,
            auth_browser=browser,
            cookie_file=self.cookie_file_input.text().strip(),
            proxy=self.proxy_input.text().strip(),
            concurrent_fragments=self.concurrency_stepper.value(),
            enable_dynamic_sniffer=self.dynamic_sniffer_cb.isChecked(),
            theme=self._current_theme_key,
            window_width=self.width(),
            window_height=self.height(),
        )
        try:
            save_settings(self._settings)
        except Exception:
            pass

    def _on_save_settings_clicked(self) -> None:
        self._persist_current_settings()
        self._append_log("设置已保存。")
        QMessageBox.information(self, "已保存", "设置已保存并立即生效。")

    def _append_log(self, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_output.appendPlainText(f"[{ts}] {message}")

    def _check_environment(self) -> None:
        ffmpeg_path = resolve_ffmpeg_path()
        if ffmpeg_path:
            self.env_ffmpeg_pill.setText("ffmpeg：已就绪")
            self.env_ffmpeg_pill.setObjectName("statusOkPill")
            self._append_log(f"已检测到 ffmpeg：{ffmpeg_path}")
        else:
            self.env_ffmpeg_pill.setText("ffmpeg：未检测到")
            self.env_ffmpeg_pill.setObjectName("statusWarnPill")

        if has_curl_cffi():
            self.env_cffi_pill.setText("curl_cffi：已就绪")
            self.env_cffi_pill.setObjectName("statusOkPill")
        else:
            self.env_cffi_pill.setText("curl_cffi：未安装")
            self.env_cffi_pill.setObjectName("statusWarnPill")

        chrome_path = find_system_chromium()
        if chrome_path:
            self.env_chrome_pill.setText("轻量 CDP Chrome：已就绪")
            self.env_chrome_pill.setObjectName("statusOkPill")
        else:
            self.env_chrome_pill.setText("轻量 CDP Chrome：未检测到")
            self.env_chrome_pill.setObjectName("statusWarnPill")

        for pill in (self.env_ffmpeg_pill, self.env_cffi_pill, self.env_chrome_pill):
            pill.style().unpolish(pill)
            pill.style().polish(pill)

        self._append_log(f"MediaVault v{__version__} 已就绪。")

    def _current_auth_config(self) -> AuthConfig:
        mode, browser = self.auth_combo.currentData() or ("none", "")
        if mode == "browser":
            return AuthConfig(mode="browser", browser=browser)
        if mode == "file":
            raw_path = self.cookie_file_input.text().strip()
            return AuthConfig(mode="file", cookie_file=Path(raw_path) if raw_path else None)
        return AuthConfig(mode="none")

    def _current_network_config(self) -> NetworkConfig:
        return NetworkConfig(
            proxy=self.proxy_input.text().strip(),
            concurrent_fragments=self.concurrency_stepper.value(),
            enable_dynamic_sniffer=self.dynamic_sniffer_cb.isChecked(),
        )

    def _update_cookie_file_row_visibility(self) -> None:
        mode, _ = self.auth_combo.currentData() or ("none", "")
        visible = mode == "file"
        self.cookie_file_label.setVisible(visible)
        self.cookie_file_input.setVisible(visible)
        self.cookie_browse_btn.setVisible(visible)

    def _on_auth_mode_changed(self) -> None:
        self._update_cookie_file_row_visibility()

    def _on_browse_cookie_file(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "选择 cookies.txt 文件",
            str(Path.home()),
            "Cookies 文件 (*.txt);;所有文件 (*)",
        )
        if chosen:
            self.cookie_file_input.setText(chosen)

    def _validate_auth_before_run(self, auth: AuthConfig) -> bool:
        if auth.mode == "file" and (not auth.cookie_file or not auth.cookie_file.exists()):
            QMessageBox.warning(self, "提示", "请先在「设置」中选择一个有效的 cookies.txt 文件。")
            return False
        return True

    def _format_user_error(self, error_msg: str) -> str:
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

    # ------------------------------------------------------------------
    # Video Tab Actions & Batch Queue
    # ------------------------------------------------------------------
    def _set_video_busy(self, parsing: bool = False, downloading: bool = False) -> None:
        busy = parsing or downloading
        self.url_input.setEnabled(not busy)
        self.paste_btn.setEnabled(not busy)
        self.parse_btn.setEnabled(not busy)
        self.quality_combo.setEnabled(not busy)
        self.container_combo.setEnabled(not busy)
        self.reset_stage_btn.setEnabled(not busy)
        self.batch_btn.setEnabled(not busy)
        self.batch_btn_welcome.setEnabled(not busy)
        self.download_btn.setEnabled(not busy)
        self.cancel_btn.setEnabled(downloading)

    def _on_paste_clicked(self) -> None:
        text = QApplication.clipboard().text().strip()
        if text:
            self.url_input.setText(text)
            self._append_log("已从剪贴板粘贴链接。")

    def _on_browse_dir(self) -> None:
        current = self.output_dir_input.text().strip() or str(Path.home() / "Downloads")
        chosen = QFileDialog.getExistingDirectory(self, "选择保存目录", current)
        if chosen:
            self.output_dir_input.setText(chosen)
            self._sync_footer_dir_label()
            self._persist_current_settings()

    def _on_open_dir(self) -> None:
        target = Path(self.output_dir_input.text().strip() or str(Path.home() / "Downloads")).expanduser()
        target.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _on_parse_clicked(self) -> None:
        url = self.url_input.text().strip()
        if not url:
            QMessageBox.warning(self, "提示", "请先输入视频网页链接。")
            return

        auth = self._current_auth_config()
        if not self._validate_auth_before_run(auth):
            return

        network = self._current_network_config()
        self._persist_current_settings()

        self.video_stage_stack.setCurrentIndex(1)
        self._set_video_busy(parsing=True)
        self.video_title_label.setText("正在解析视频信息...")
        self.thumbnail_label.setPixmap(QPixmap())
        self.thumbnail_label.setText("解析中...")
        self.status_label.setText("正在解析视频信息...")
        self.stats_label.setText("")
        self.progress_bar.setRange(0, 0)
        self._append_log(f"开始解析：{url}")

        self._parse_worker = ParseWorker(url, auth=auth, network=network)
        self._track_worker(self._parse_worker)
        self._parse_worker.status_changed.connect(self._on_worker_status)
        self._parse_worker.parsed.connect(self._on_parse_success)
        self._parse_worker.failed.connect(self._on_parse_failed)
        self._parse_worker.start()

    def _on_worker_status(self, message: str) -> None:
        self.status_label.setText(message)
        self._append_log(message)

    def _on_parse_success(self, info: VideoInfo) -> None:
        self._current_video = info
        self.video_stage_stack.setCurrentIndex(1)
        self._set_video_busy(parsing=False, downloading=False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.status_label.setText("解析完成，可直接点击「开始下载」")

        self.video_title_label.setText(info.title)
        self.source_pill.setText(f"来源：{info.extractor}")
        self.uploader_pill.setText(f"作者：{info.uploader[:22]}")
        self.duration_pill.setText(f"时长：{info.human_duration}")
        self.formats_pill.setText(f"可选流：{len(info.formats)}")

        self.quality_combo.clear()
        self.quality_combo.addItem("自动选择最佳画质（推荐）", userData=None)
        for fmt in info.formats:
            self.quality_combo.addItem(fmt.display_label(), userData=fmt)

        self._append_log(f"解析成功：{info.title}（{len(info.formats)} 个可选流，引擎：{info.extractor}）")

        self.thumbnail_label.setPixmap(QPixmap())
        self.thumbnail_label.setText("加载封面...")
        if info.thumbnail_url:
            self._thumbnail_worker = ThumbnailWorker(
                info.thumbnail_url,
                referer=info.url,
                proxy=self.proxy_input.text().strip(),
            )
            self._track_worker(self._thumbnail_worker)
            self._thumbnail_worker.loaded.connect(self._on_thumbnail_loaded)
            self._thumbnail_worker.start()
        else:
            self.thumbnail_label.setText("无封面")

    def _on_parse_failed(self, error_msg: str) -> None:
        self._set_video_busy(parsing=False, downloading=False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.status_label.setText("解析失败")
        if self._current_video is None:
            self.video_stage_stack.setCurrentIndex(0)
        self._append_log(f"解析失败：{error_msg}")
        QMessageBox.critical(self, "解析失败", f"无法解析该链接：\n{self._format_user_error(error_msg)}")

    def _on_thumbnail_loaded(self, raw_bytes: bytes) -> None:
        pixmap = QPixmap()
        if pixmap.loadFromData(raw_bytes):
            scaled = pixmap.scaled(
                self.thumbnail_label.size(),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.thumbnail_label.setPixmap(scaled)
        else:
            self.thumbnail_label.setText("封面加载失败")

    def _on_batch_queue_clicked(self) -> None:
        dlg = BatchQueueDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        urls = dlg.urls()
        if not urls:
            QMessageBox.warning(self, "提示", "未检测到有效的 http/https 链接。")
            return
        auth = self._current_auth_config()
        if not self._validate_auth_before_run(auth):
            return
        self._persist_current_settings()

        container = str(self.container_combo.currentData() or "mp4")
        output_dir = Path(self.output_dir_input.text().strip() or str(Path.home() / "Downloads"))
        network = self._current_network_config()
        media_type = "audio" if container in {"mp3", "m4a"} else "video"

        self._batch_session_ids = []
        # Add in reverse order so the first pasted URL appears at the top and starts first.
        new_tasks: list[DownloadTask] = []
        for idx, u in enumerate(urls, start=1):
            req = DownloadRequest(
                url=u,
                output_dir=output_dir,
                format_selector=build_format_selector(None, container),
                merge_output_format=container,
                auth=auth,
                network=network,
            )
            task = DownloadTask(
                task_id=f"vid_{uuid.uuid4().hex[:8]}",
                title=f"队列任务 #{idx} · {u[:48]}",
                url=u,
                media_type=media_type,
                status="queued",
                stats_text="排队等待中...",
                request=req,
            )
            new_tasks.append(task)
            self._batch_session_ids.append(task.task_id)

        for task in reversed(new_tasks):
            self._tasks.insert(0, task)
            self._task_by_id[task.task_id] = task

        self._update_sidebar_download_badge()
        self._set_download_filter("all")
        self._switch_to_tab(2)
        self._append_log(f"已添加 {len(urls)} 条链接到下载列表。")
        self._pump_download_queue()

    def _pump_download_queue(self) -> None:
        """Start the next queued video/audio task if no download is currently active."""
        if self._active_task_id is not None:
            return

        # Pick the earliest queued task from the top batch/queue.
        queued = [t for t in self._tasks if t.status == "queued" and t.request is not None]
        if not queued:
            self._set_video_busy(parsing=False, downloading=False)
            if self._batch_session_ids:
                session_tasks = [self._task_by_id[tid] for tid in self._batch_session_ids if tid in self._task_by_id]
                done_cnt = sum(1 for t in session_tasks if t.status == "done")
                failed_tasks = [t for t in session_tasks if t.status == "failed"]
                self._batch_session_ids = []
                summary = f"批量队列完成：成功 {done_cnt} 条，失败 {len(failed_tasks)} 条。"
                self._append_log(summary)
                if failed_tasks:
                    reasons = "\n".join(
                        f"• {t.url}\n  原因：{(t.error_message or '未知错误').splitlines()[0]}"
                        for t in failed_tasks[:6]
                    )
                    QMessageBox.warning(
                        self,
                        "批量下载完成（部分失败）",
                        f"{summary}\n\n失败明细（可在下载列表中点击「重试」）：\n{reasons}",
                    )
                else:
                    QMessageBox.information(self, "批量下载完成", summary)
            return

        next_task = queued[0]
        assert next_task.request is not None
        self._active_task_id = next_task.task_id
        next_task.status = "downloading"
        next_task.percent = 0.0
        next_task.stats_text = "正在启动下载..."
        self._refresh_single_task_card(next_task.task_id)

        self._set_video_busy(downloading=True)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.status_label.setText(f"正在下载：{next_task.title[:36]}")
        self.stats_label.setText("")
        self._append_log(f"开始下载：{next_task.url}")

        self._download_worker = DownloadWorker(next_task.request)
        self._track_worker(self._download_worker)
        self._download_worker.progress.connect(self._on_download_progress)
        self._download_worker.finished_ok.connect(self._on_download_finished)
        self._download_worker.cancelled.connect(self._on_download_cancelled)
        self._download_worker.failed.connect(self._on_download_failed)
        self._download_worker.start()

    def _on_download_clicked(self) -> None:
        url = self.url_input.text().strip()
        if not url:
            QMessageBox.warning(self, "提示", "请先输入视频网页链接。")
            return

        auth = self._current_auth_config()
        if not self._validate_auth_before_run(auth):
            return

        network = self._current_network_config()
        self._persist_current_settings()

        output_dir = Path(self.output_dir_input.text().strip() or str(Path.home() / "Downloads"))
        selected_format: VideoFormat | None = self.quality_combo.currentData()
        container = str(self.container_combo.currentData() or "mp4")

        if self._current_video and self._current_video.url != url:
            selected_format = None

        direct_url: str | None = None
        referer: str | None = None
        if selected_format and selected_format.direct_url:
            direct_url = selected_format.direct_url
            referer = selected_format.referer
        elif (
            selected_format is None
            and self._current_video
            and self._current_video.url == url
            and self._current_video.formats
            and self._current_video.formats[0].direct_url
        ):
            direct_url = self._current_video.formats[0].direct_url
            referer = self._current_video.formats[0].referer

        format_selector = "best" if direct_url else build_format_selector(selected_format, container)
        request = DownloadRequest(
            url=url,
            output_dir=output_dir,
            format_selector=format_selector,
            merge_output_format=container,
            auth=auth,
            network=network,
            direct_url=direct_url,
            referer=referer,
        )

        title = (
            self._current_video.title if (self._current_video and self._current_video.url == url) else url[:60]
        )
        media_type = "audio" if container in {"mp3", "m4a"} else "video"
        task = DownloadTask(
            task_id=f"vid_{uuid.uuid4().hex[:8]}",
            title=title,
            url=url,
            media_type=media_type,
            status="queued",
            stats_text="准备下载...",
            request=request,
        )
        self._add_task(task)
        self._pump_download_queue()

    def _on_cancel_clicked(self) -> None:
        if self._download_worker and self._download_worker.isRunning():
            self._download_worker.cancel()
            self.cancel_btn.setEnabled(False)
            self.status_label.setText("正在取消下载...")
            self._append_log("已请求取消下载...")

    def _on_download_progress(self, progress: DownloadProgress) -> None:
        task = self._task_by_id.get(self._active_task_id or "")
        if progress.status == "downloading":
            self.progress_bar.setValue(int(progress.percent))
            if progress.message and "重试" in progress.message:
                self.status_label.setText(progress.message)
                self._append_log(progress.message)
            else:
                self.status_label.setText(f"正在下载... {progress.percent:.1f}%")
            parts = []
            if progress.total_bytes:
                parts.append(f"{format_bytes(progress.downloaded_bytes)} / {format_bytes(progress.total_bytes)}")
            elif progress.downloaded_bytes:
                parts.append(format_bytes(progress.downloaded_bytes))
            if progress.speed:
                parts.append(f"{format_bytes(progress.speed)}/s")
            if progress.eta is not None:
                parts.append(f"剩余 {format_duration(progress.eta)}")
            stats_str = "  ·  ".join(parts)
            self.stats_label.setText(stats_str)
            if task is not None:
                task.percent = progress.percent
                task.stats_text = stats_str or progress.message or "正在下载..."
                self._refresh_single_task_card(task.task_id)
        elif progress.status == "postprocessing":
            self.progress_bar.setValue(100)
            msg = progress.message or "正在合并/转码..."
            self.status_label.setText(msg)
            self.stats_label.setText("ffmpeg 处理中")
            if task is not None:
                task.percent = 100.0
                task.stats_text = msg
                self._refresh_single_task_card(task.task_id)

    def _on_download_finished(self, filepath: str) -> None:
        task = self._task_by_id.get(self._active_task_id or "")
        was_batch = bool(self._batch_session_ids)
        self._active_task_id = None

        if task is not None:
            task.status = "done"
            task.percent = 100.0
            task.filepath = filepath
            task.timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if filepath and task.title.startswith("队列任务 #"):
                task.title = Path(filepath).stem
            if filepath:
                append_history(
                    HistoryEntry(
                        title=task.title,
                        url=task.url,
                        filepath=filepath,
                        media_type=task.media_type,
                        timestamp=task.timestamp,
                    )
                )
            self._refresh_single_task_card(task.task_id)
            self._append_log(f"下载完成：{filepath or task.title}")

        # Continue queue if more queued tasks exist.
        if any(t.status == "queued" and t.request is not None for t in self._tasks):
            self._pump_download_queue()
            return

        if was_batch:
            self._pump_download_queue()
            return

        self._set_video_busy(parsing=False, downloading=False)
        self.progress_bar.setValue(100)
        self.status_label.setText("下载完成")
        self.stats_label.setText("")

        if filepath:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Information)
            box.setWindowTitle("下载完成")
            box.setText(f"文件已保存到：\n{filepath}")
            reveal_btn = box.addButton("在 Finder 中显示", QMessageBox.ButtonRole.ActionRole)
            box.addButton("好", QMessageBox.ButtonRole.AcceptRole)
            box.exec()
            if box.clickedButton() == reveal_btn:
                reveal_in_finder(filepath)
        else:
            QMessageBox.information(self, "下载完成", "下载完成。")

    def _on_download_cancelled(self) -> None:
        task = self._task_by_id.get(self._active_task_id or "")
        self._active_task_id = None
        if task is not None:
            task.status = "cancelled"
            task.stats_text = "已由用户取消"
            self._refresh_single_task_card(task.task_id)

        self._append_log("下载已取消。")
        if any(t.status == "queued" and t.request is not None for t in self._tasks):
            self._pump_download_queue()
            return

        # Clear any lingering batch session so subsequent single downloads aren't misclassified.
        self._batch_session_ids = []
        self._set_video_busy(parsing=False, downloading=False)
        self.status_label.setText("下载已取消")
        self.stats_label.setText("")

    def _on_download_failed(self, error_msg: str) -> None:
        task = self._task_by_id.get(self._active_task_id or "")
        was_batch = bool(self._batch_session_ids)
        self._active_task_id = None

        if task is not None:
            task.status = "failed"
            task.error_message = error_msg
            task.timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._refresh_single_task_card(task.task_id)

        self._append_log(f"下载失败：{error_msg}")
        if any(t.status == "queued" and t.request is not None for t in self._tasks):
            self._pump_download_queue()
            return

        if was_batch:
            self._pump_download_queue()
            return

        self._set_video_busy(parsing=False, downloading=False)
        self.status_label.setText("下载失败")
        self.stats_label.setText("")
        QMessageBox.critical(self, "下载失败", f"下载过程中发生错误：\n{self._format_user_error(error_msg)}")

    # ------------------------------------------------------------------
    # Image Tab Actions
    # ------------------------------------------------------------------
    def _set_image_busy(self, scanning: bool = False, saving: bool = False) -> None:
        busy = scanning or saving
        self.img_url_input.setEnabled(not busy)
        self.img_paste_btn.setEnabled(not busy)
        self.img_scan_btn.setEnabled(not busy)
        self.img_ext_combo.setEnabled(not busy)
        self.img_size_combo.setEnabled(not busy)
        self.img_filter_icons_cb.setEnabled(not busy)
        self.img_select_all_btn.setEnabled(not busy)
        self.img_clear_sel_btn.setEnabled(not busy)
        self.img_cancel_btn.setEnabled(saving)
        if busy:
            self.img_save_btn.setEnabled(False)
        else:
            self._update_image_count_pill()

    def _on_img_paste_clicked(self) -> None:
        text = QApplication.clipboard().text().strip()
        if text:
            self.img_url_input.setText(text)

    def _on_scan_images_clicked(self) -> None:
        url = self.img_url_input.text().strip()
        if not url:
            QMessageBox.warning(self, "提示", "请先输入要检索图片的网页链接。")
            return

        self._image_scan_gen += 1
        if self._image_thumb_worker and self._image_thumb_worker.isRunning():
            self._image_thumb_worker.stop()

        self._persist_current_settings()
        self._set_image_busy(scanning=True)
        self.img_progress_bar.setRange(0, 0)
        self.img_status_label.setText("正在检索网页图片...")
        self.img_stats_label.setText("")
        self.image_gallery.clear()
        self.gallery_stack.setCurrentIndex(0)
        self._gallery_items_by_url.clear()
        self._thumb_cache.clear()
        self._raw_image_cache.clear()

        self._image_scan_worker = ImageScanWorker(url, network=self._current_network_config())
        self._track_worker(self._image_scan_worker)
        self._image_scan_worker.status_changed.connect(self.img_status_label.setText)
        self._image_scan_worker.scanned.connect(self._on_images_scanned)
        self._image_scan_worker.failed.connect(self._on_images_scan_failed)
        self._image_scan_worker.start()

    def _on_images_scanned(self, result: ImageScanResult) -> None:
        self._image_scan_result = result
        self._set_image_busy(scanning=False, saving=False)
        self.img_progress_bar.setRange(0, 100)
        self.img_progress_bar.setValue(0)
        extra_hint = "（缩略图预览前 60 张，全选仍可保存全部）" if len(result.images) > 60 else "（双击可预览大图）"
        self.img_status_label.setText(
            f"检索完成（{result.source}）：共发现 {len(result.images)} 张图片{extra_hint}"
        )
        self.img_stats_label.setText(result.page_title[:36])
        self._refresh_image_gallery()

        if result.images:
            self._image_thumb_worker = ImageThumbBatchWorker(
                result.images,
                proxy=self.proxy_input.text().strip(),
                generation=self._image_scan_gen,
            )
            self._track_worker(self._image_thumb_worker)
            self._image_thumb_worker.thumb_ready.connect(self._on_gallery_thumb_ready)
            self._image_thumb_worker.start()

    def _on_images_scan_failed(self, error_msg: str) -> None:
        self._set_image_busy(scanning=False, saving=False)
        self.img_progress_bar.setRange(0, 100)
        self.img_progress_bar.setValue(0)
        self.img_status_label.setText("图片检索失败")
        QMessageBox.critical(self, "检索失败", f"无法检索网页图片：\n{self._format_user_error(error_msg)}")

    def _filtered_images(self) -> list[ImageItem]:
        if not self._image_scan_result:
            return []
        target_ext = str(self.img_ext_combo.currentData() or "all")
        min_px = int(self.img_size_combo.currentData() or 0)
        hide_icons = self.img_filter_icons_cb.isChecked()
        out: list[ImageItem] = []
        for img in self._image_scan_result.images:
            if hide_icons and img.is_likely_icon:
                continue
            if target_ext != "all" and img.ext != target_ext:
                continue
            if min_px > 0 and img.width is not None and img.height is not None:
                if max(img.width, img.height) < min_px:
                    continue
            out.append(img)
        return out

    def _refresh_image_gallery(self) -> None:
        self.image_gallery.blockSignals(True)
        self.image_gallery.clear()
        self._gallery_items_by_url.clear()

        theme = get_theme(self._current_theme_key)
        filtered = self._filtered_images()
        for img in filtered:
            dim_text = f" ({img.width}×{img.height})" if (img.width and img.height) else ""
            short_name = img.filename if len(img.filename) <= 16 else f"{img.filename[:13]}..."
            label = f"{short_name}\n{img.ext.upper()}{dim_text}"
            icon = self._thumb_cache.get(img.url) or _make_placeholder_icon(
                img.ext.upper(), bg=theme.input_bg, fg=theme.text_muted
            )

            list_item = QListWidgetItem(icon, label)
            list_item.setFlags(list_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            list_item.setCheckState(Qt.CheckState.Checked)
            list_item.setToolTip(f"{img.filename}\n{img.url}")
            list_item.setData(Qt.ItemDataRole.UserRole, img)
            self.image_gallery.addItem(list_item)
            self._gallery_items_by_url[img.url] = list_item

        self.image_gallery.blockSignals(False)
        self.gallery_stack.setCurrentIndex(1 if filtered else 0)
        self._update_image_count_pill()

    def _on_gallery_thumb_ready(self, generation: int, url: str, raw_bytes: bytes) -> None:
        if generation != self._image_scan_gen:
            return
        pix = QPixmap()
        if not pix.loadFromData(raw_bytes):
            return
        scaled = pix.scaled(
            116,
            82,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        icon = QIcon(scaled)
        self._thumb_cache[url] = icon
        item = self._gallery_items_by_url.get(url)
        if item is not None:
            item.setIcon(icon)
            img = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(img, ImageItem) and (img.width is None or img.height is None):
                img.width = pix.width()
                img.height = pix.height()
                short_name = img.filename if len(img.filename) <= 16 else f"{img.filename[:13]}..."
                item.setText(f"{short_name}\n{img.ext.upper()} ({img.width}×{img.height})")

    def _cache_preview_bytes(self, url: str, raw: bytes) -> None:
        self._raw_image_cache[url] = raw
        self._raw_image_cache.move_to_end(url)
        while len(self._raw_image_cache) > 6:
            self._raw_image_cache.popitem(last=False)

    def _on_gallery_item_double_clicked(self, item: QListWidgetItem) -> None:
        img = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(img, ImageItem):
            return
        raw = self._raw_image_cache.get(img.url)
        dlg = ImagePreviewDialog(img, raw, self)
        if raw is None:
            preview_worker = ThumbnailWorker(
                img.url,
                referer=img.referer,
                proxy=self.proxy_input.text().strip(),
                timeout=12,
            )
            self._track_worker(preview_worker)

            def _on_loaded(data: bytes, target_url: str = img.url, target_dlg: ImagePreviewDialog = dlg) -> None:
                self._cache_preview_bytes(target_url, data)
                if target_dlg.isVisible():
                    target_dlg.set_image_bytes(data)

            def _on_failed(target_dlg: ImagePreviewDialog = dlg) -> None:
                if target_dlg.isVisible():
                    target_dlg.set_load_failed()

            preview_worker.loaded.connect(_on_loaded)
            preview_worker.failed.connect(_on_failed)
            preview_worker.start()
        dlg.exec()

    def _selected_gallery_images(self) -> list[ImageItem]:
        selected: list[ImageItem] = []
        for idx in range(self.image_gallery.count()):
            item = self.image_gallery.item(idx)
            if item and item.checkState() == Qt.CheckState.Checked:
                img = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(img, ImageItem):
                    selected.append(img)
        return selected

    def _update_image_count_pill(self) -> None:
        total = self.image_gallery.count()
        checked = len(self._selected_gallery_images())
        self.img_count_pill.setText(f"已选 {checked} / 共 {total} 张")
        self.img_save_btn.setEnabled(checked > 0 and not self.img_cancel_btn.isEnabled())

    def _on_img_select_all(self) -> None:
        self.image_gallery.blockSignals(True)
        for idx in range(self.image_gallery.count()):
            item = self.image_gallery.item(idx)
            if item:
                item.setCheckState(Qt.CheckState.Checked)
        self.image_gallery.blockSignals(False)
        self._update_image_count_pill()

    def _on_img_clear_selection(self) -> None:
        self.image_gallery.blockSignals(True)
        for idx in range(self.image_gallery.count()):
            item = self.image_gallery.item(idx)
            if item:
                item.setCheckState(Qt.CheckState.Unchecked)
        self.image_gallery.blockSignals(False)
        self._update_image_count_pill()

    def _on_save_images_clicked(self) -> None:
        selected = self._selected_gallery_images()
        if not selected:
            QMessageBox.warning(self, "提示", "请先勾选至少一张图片。")
            return

        output_dir = Path(self.output_dir_input.text().strip() or str(Path.home() / "Downloads"))
        subfolder = self._image_scan_result.page_title if self._image_scan_result else "images"

        self._set_image_busy(saving=True)
        self.img_progress_bar.setRange(0, len(selected))
        self.img_progress_bar.setValue(0)
        self.img_status_label.setText(f"正在并发保存 {len(selected)} 张图片...")
        self.img_stats_label.setText("")

        img_task = DownloadTask(
            task_id=f"img_{uuid.uuid4().hex[:8]}",
            title=f"{subfolder}（{len(selected)} 张图片）",
            url=self._image_scan_result.page_url if self._image_scan_result else "",
            media_type="images",
            status="downloading",
            percent=0.0,
            stats_text=f"0 / {len(selected)} 张",
        )
        self._active_image_task_id = img_task.task_id
        self._add_task(img_task)

        self._image_download_worker = ImageDownloadWorker(
            items=selected,
            output_dir=output_dir,
            subfolder_name=subfolder,
            network=self._current_network_config(),
        )
        self._track_worker(self._image_download_worker)
        self._image_download_worker.progress.connect(self._on_img_batch_progress)
        self._image_download_worker.finished_ok.connect(self._on_img_batch_finished)
        self._image_download_worker.cancelled.connect(self._on_img_batch_cancelled)
        self._image_download_worker.failed.connect(self._on_img_batch_failed)
        self._image_download_worker.start()

    def _on_img_cancel_clicked(self) -> None:
        if self._image_download_worker and self._image_download_worker.isRunning():
            self._image_download_worker.cancel()
            self.img_cancel_btn.setEnabled(False)
            self.img_status_label.setText("正在取消批量保存...")

    def _on_img_batch_progress(self, progress: ImageBatchProgress) -> None:
        self.img_progress_bar.setValue(progress.completed)
        self.img_status_label.setText(f"正在保存图片... {progress.completed} / {progress.total}")
        stats = f"成功 {progress.succeeded} · 失败 {progress.failed} · {progress.current_file}"
        self.img_stats_label.setText(stats)
        task = self._task_by_id.get(self._active_image_task_id or "")
        if task is not None:
            task.percent = (progress.completed / max(progress.total, 1)) * 100.0
            task.stats_text = stats
            self._refresh_single_task_card(task.task_id)

    def _on_img_batch_finished(self, succeeded: int, failed: int, folder: str) -> None:
        self._set_image_busy(scanning=False, saving=False)
        self.img_status_label.setText(f"图片保存完成（成功 {succeeded} 张，失败 {failed} 张）")
        self.img_stats_label.setText("")
        task = self._task_by_id.get(self._active_image_task_id or "")
        self._active_image_task_id = None
        if task is not None:
            task.status = "done" if succeeded > 0 else "failed"
            task.percent = 100.0
            task.filepath = folder
            task.timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if succeeded == 0 and failed > 0:
                task.error_message = f"共 {failed} 张图片下载失败，请检查代理或目标防盗链设置。"
            self._refresh_single_task_card(task.task_id)
        if succeeded > 0:
            title = self._image_scan_result.page_title if self._image_scan_result else "图片批量保存"
            url = self._image_scan_result.page_url if self._image_scan_result else ""
            append_history(
                HistoryEntry(
                    title=f"{title}（{succeeded} 张）",
                    url=url,
                    filepath=folder,
                    media_type="images",
                )
            )

        msg = f"已保存 {succeeded} 张图片到：\n{folder}"
        if failed:
            msg += f"\n（另有 {failed} 张下载失败或被跳过）"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle("批量保存完成")
        box.setText(msg)
        reveal_btn = box.addButton("在 Finder 中显示", QMessageBox.ButtonRole.ActionRole)
        box.addButton("好", QMessageBox.ButtonRole.AcceptRole)
        box.exec()
        if box.clickedButton() == reveal_btn:
            reveal_in_finder(folder)

    def _on_img_batch_cancelled(self, succeeded: int, _failed: int, folder: str) -> None:
        self._set_image_busy(scanning=False, saving=False)
        self.img_status_label.setText(f"批量保存已取消（已保存 {succeeded} 张）")
        self.img_stats_label.setText("")
        task = self._task_by_id.get(self._active_image_task_id or "")
        self._active_image_task_id = None
        if task is not None:
            task.status = "cancelled"
            task.filepath = folder if succeeded > 0 else ""
            task.stats_text = f"已由用户取消（已保存 {succeeded} 张）"
            task.timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._refresh_single_task_card(task.task_id)

    def _on_img_batch_failed(self, error_msg: str) -> None:
        self._set_image_busy(scanning=False, saving=False)
        self.img_status_label.setText("图片保存失败")
        task = self._task_by_id.get(self._active_image_task_id or "")
        self._active_image_task_id = None
        if task is not None:
            task.status = "failed"
            task.error_message = error_msg
            self._refresh_single_task_card(task.task_id)
        QMessageBox.critical(self, "保存失败", f"批量保存图片时出错：\n{error_msg}")

    # ------------------------------------------------------------------
    # Safe QThread Lifecycle & Clean Shutdown
    # ------------------------------------------------------------------
    def _track_worker(self, worker: QThread) -> None:
        """Retain a strong Python reference until the OS thread has fully exited."""
        self._active_workers.add(worker)
        worker.finished.connect(lambda w=worker: self._release_worker(w))

    def _release_worker(self, worker: QThread) -> None:
        self._active_workers.discard(worker)
        worker.deleteLater()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._persist_current_settings()
        if self._download_worker and self._download_worker.isRunning():
            self._download_worker.cancel()
        if self._image_download_worker and self._image_download_worker.isRunning():
            self._image_download_worker.cancel()
        if self._image_thumb_worker and self._image_thumb_worker.isRunning():
            self._image_thumb_worker.stop()
        for worker in list(self._active_workers):
            if worker.isRunning():
                worker.wait(2000)
        super().closeEvent(event)
