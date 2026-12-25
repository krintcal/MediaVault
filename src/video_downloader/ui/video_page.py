"""Page 1: Progressive Video & Audio Workspace with clipboard-watch banner and concurrent queuing."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from video_downloader.download_manager import DownloadManager
from video_downloader.downloader import build_format_selector, needs_browser_auth_assist
from video_downloader.models import (
    DownloadRequest,
    PlaylistInfo,
    VideoFormat,
    VideoInfo,
    validate_clip_range,
)
from video_downloader.ui.dialogs import (
    CONTROL_HEIGHT,
    AuthAssistDialog,
    BatchQueueDialog,
    PlaylistPickerDialog,
    format_user_error,
    short_path,
)
from video_downloader.ui.settings_page import SettingsPage
from video_downloader.ui.styles import ThemePalette
from video_downloader.ui.widgets import CleanComboBox, EmptyStateWidget, ToggleSwitch
from video_downloader.workers import ParseWorker, PlaylistParseWorker, ThumbnailWorker


class VideoPage(QWidget):
    """Video/Audio parsing and download workspace delegating execution to DownloadManager."""

    open_downloads_requested = Signal()
    settings_persist_requested = Signal()

    def __init__(
        self,
        settings_page: SettingsPage,
        download_manager: DownloadManager,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings_page
        self._manager = download_manager
        self._current_video: VideoInfo | None = None
        self._latest_task_id: str | None = None
        self._pending_clipboard_url: str = ""
        self._parse_worker: ParseWorker | None = None
        self._playlist_worker: PlaylistParseWorker | None = None
        self._thumbnail_worker: ThumbnailWorker | None = None
        self._tracked_workers: set[QThread] = set()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        # 0. Non-intrusive Clipboard Banner (hidden until clipboard watcher spots a new URL)
        self._clip_banner = QFrame()
        self._clip_banner.setObjectName("card")
        self._clip_banner.setVisible(False)
        cb_layout = QHBoxLayout(self._clip_banner)
        cb_layout.setContentsMargins(14, 8, 14, 8)
        cb_layout.setSpacing(10)
        self._clip_label = QLabel("")
        self._clip_label.setObjectName("sectionTitle")
        self._clip_parse_btn = QPushButton("立即解析")
        self._clip_parse_btn.setObjectName("primaryButton")
        self._clip_parse_btn.setFixedHeight(28)
        self._clip_parse_btn.clicked.connect(self._on_clipboard_accept)
        self._clip_dismiss_btn = QPushButton("忽略")
        self._clip_dismiss_btn.setObjectName("ghostButton")
        self._clip_dismiss_btn.setFixedHeight(28)
        self._clip_dismiss_btn.clicked.connect(self._hide_clipboard_banner)
        cb_layout.addWidget(self._clip_label, stretch=1)
        cb_layout.addWidget(self._clip_parse_btn)
        cb_layout.addWidget(self._clip_dismiss_btn)
        layout.addWidget(self._clip_banner)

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
        self.url_input.returnPressed.connect(self.parse_current_url)

        self.paste_btn = QPushButton("粘贴")
        self.paste_btn.setFixedHeight(42)
        self.paste_btn.setMinimumWidth(68)
        self.paste_btn.clicked.connect(self._on_paste_clicked)

        self.parse_btn = QPushButton("解析链接")
        self.parse_btn.setObjectName("primaryButton")
        self.parse_btn.setFixedHeight(42)
        self.parse_btn.setMinimumWidth(104)
        self.parse_btn.clicked.connect(self.parse_current_url)

        hero_layout.addWidget(self.url_input, stretch=1)
        hero_layout.addWidget(self.paste_btn)
        hero_layout.addWidget(self.parse_btn)
        layout.addWidget(hero_bar)

        # 2. Central Progressive Stage
        self.stage_stack = QStackedWidget()

        welcome_card = QFrame()
        welcome_card.setObjectName("card")
        w_layout = QVBoxLayout(welcome_card)
        w_layout.setContentsMargins(28, 28, 28, 28)
        w_layout.setSpacing(16)
        w_layout.addStretch()

        self.video_empty = EmptyStateWidget(
            "empty_video",
            "准备好抓取你的下一个视频",
            "粘贴 B站、YouTube、常见公开视频站或网盘分享页链接即可解析\n支持多任务并发下载、断点续传、无损合并与音频提取",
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
        self.stage_stack.addWidget(welcome_card)

        studio_wrapper = QWidget()
        sw_layout = QVBoxLayout(studio_wrapper)
        sw_layout.setContentsMargins(0, 0, 0, 0)
        sw_layout.setSpacing(12)

        media_card = QFrame()
        media_card.setObjectName("card")
        media_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        m_layout = QVBoxLayout(media_card)
        m_layout.setContentsMargins(20, 20, 20, 20)
        m_layout.setSpacing(16)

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
        self.uploader_pill = QLabel("作者：-")
        self.duration_pill = QLabel("时长：-")
        self.formats_pill = QLabel("可选流：-")
        for p in (self.source_pill, self.uploader_pill, self.duration_pill, self.formats_pill):
            p.setObjectName("badgePill")
            pill_row.addWidget(p)

        self.open_playlist_btn = QPushButton("展开合集选集...")
        self.open_playlist_btn.setObjectName("themeChip")
        self.open_playlist_btn.setFixedHeight(26)
        self.open_playlist_btn.setVisible(False)
        self.open_playlist_btn.clicked.connect(self._on_open_playlist_clicked)
        pill_row.addWidget(self.open_playlist_btn)
        pill_row.addStretch()

        meta_col.addWidget(self.video_title_label)
        meta_col.addLayout(pill_row)
        meta_col.addStretch()
        top_meta.addLayout(meta_col, stretch=1)
        m_layout.addLayout(top_meta)

        div1 = QFrame()
        div1.setObjectName("divider")
        m_layout.addWidget(div1)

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
        for text, val in (
            ("MP4（兼容性最好）", "mp4"),
            ("MKV（无损封装）", "mkv"),
            ("WebM", "webm"),
            ("仅提取音频 MP3（320kbps）", "mp3"),
            ("仅提取音频 M4A", "m4a"),
            ("保持原格式 (Auto)", "auto"),
        ):
            self.container_combo.addItem(text, userData=val)

        sel_grid.addWidget(q_lbl, 0, 0)
        sel_grid.addWidget(f_lbl, 0, 1)
        sel_grid.addWidget(self.quality_combo, 1, 0)
        sel_grid.addWidget(self.container_combo, 1, 1)
        sel_grid.setColumnStretch(0, 3)
        sel_grid.setColumnStretch(1, 2)
        m_layout.addLayout(sel_grid)

        # Collapsible Advanced Options (Subtitles, Cover Thumbnail, Clip Range)
        adv_header_row = QHBoxLayout()
        self.toggle_adv_btn = QPushButton("进阶选项（字幕 · 封面 · 裁剪）▾")
        self.toggle_adv_btn.setObjectName("ghostButton")
        self.toggle_adv_btn.clicked.connect(self._on_toggle_advanced)
        adv_header_row.addWidget(self.toggle_adv_btn)
        adv_header_row.addStretch()
        m_layout.addLayout(adv_header_row)

        self.adv_panel = QWidget()
        self.adv_panel.setVisible(False)
        adv_grid = QGridLayout(self.adv_panel)
        adv_grid.setContentsMargins(0, 4, 0, 2)
        adv_grid.setHorizontalSpacing(12)
        adv_grid.setVerticalSpacing(8)

        sub_lbl = QLabel("字幕")
        sub_lbl.setObjectName("sectionTitle")
        self.subtitle_mode_combo = CleanComboBox()
        self.subtitle_mode_combo.setFixedHeight(32)
        for text, val in (
            ("不下载字幕", "none"),
            ("外挂字幕 (.srt)", "external_srt"),
            ("外挂字幕 (.vtt)", "external_vtt"),
            ("内嵌到视频", "embed"),
        ):
            self.subtitle_mode_combo.addItem(text, userData=val)
        self.subtitle_mode_combo.currentIndexChanged.connect(self._sync_advanced_summary)

        sub_lang_lbl = QLabel("语言")
        sub_lang_lbl.setObjectName("sectionTitle")
        self.subtitle_lang_combo = CleanComboBox()
        self.subtitle_lang_combo.setFixedHeight(32)
        self._reset_subtitle_lang_options([])
        self.subtitle_lang_combo.currentIndexChanged.connect(self._sync_advanced_summary)

        clip_lbl = QLabel("片段裁剪")
        clip_lbl.setObjectName("sectionTitle")
        clip_row = QHBoxLayout()
        clip_row.setSpacing(6)
        self.clip_start_input = QLineEdit()
        self.clip_start_input.setFixedHeight(32)
        self.clip_start_input.setPlaceholderText("开始 如 00:30")
        self.clip_start_input.textChanged.connect(self._sync_advanced_summary)
        dash_lbl = QLabel("-")
        dash_lbl.setObjectName("metaText")
        self.clip_end_input = QLineEdit()
        self.clip_end_input.setFixedHeight(32)
        self.clip_end_input.setPlaceholderText("结束 如 02:15（留空到结尾）")
        self.clip_end_input.textChanged.connect(self._sync_advanced_summary)
        clip_row.addWidget(self.clip_start_input, stretch=1)
        clip_row.addWidget(dash_lbl)
        clip_row.addWidget(self.clip_end_input, stretch=1)

        self.save_thumb_cb = ToggleSwitch("同时保存高清封面 (.jpg)", checked=False)
        self.save_thumb_cb.toggled.connect(self._sync_advanced_summary)

        adv_grid.addWidget(sub_lbl, 0, 0)
        adv_grid.addWidget(self.subtitle_mode_combo, 0, 1)
        adv_grid.addWidget(sub_lang_lbl, 0, 2)
        adv_grid.addWidget(self.subtitle_lang_combo, 0, 3)
        adv_grid.addWidget(clip_lbl, 1, 0)
        adv_grid.addLayout(clip_row, 1, 1, 1, 2)
        adv_grid.addWidget(self.save_thumb_cb, 1, 3)
        adv_grid.setColumnStretch(1, 2)
        adv_grid.setColumnStretch(3, 2)
        m_layout.addWidget(self.adv_panel)

        div2 = QFrame()
        div2.setObjectName("divider")
        m_layout.addWidget(div2)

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
        self.progress_bar.setFixedHeight(8)
        m_layout.addWidget(self.progress_bar)

        action_row = QHBoxLayout()
        action_row.setSpacing(10)
        self.reset_stage_btn = QPushButton("清空")
        self.reset_stage_btn.setFixedHeight(CONTROL_HEIGHT)
        self.reset_stage_btn.clicked.connect(self._on_reset_stage)

        self.batch_btn = QPushButton("批量队列...")
        self.batch_btn.setFixedHeight(CONTROL_HEIGHT)
        self.batch_btn.clicked.connect(self._on_batch_queue_clicked)

        self.goto_downloads_btn = QPushButton("查看下载列表 →")
        self.goto_downloads_btn.setObjectName("ghostButton")
        self.goto_downloads_btn.setFixedHeight(CONTROL_HEIGHT)
        self.goto_downloads_btn.clicked.connect(self.open_downloads_requested.emit)

        self.cancel_btn = QPushButton("取消当前")
        self.cancel_btn.setObjectName("dangerButton")
        self.cancel_btn.setFixedHeight(CONTROL_HEIGHT)
        self.cancel_btn.setMinimumWidth(92)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._on_cancel_latest)

        self.download_btn = QPushButton("加入下载")
        self.download_btn.setObjectName("primaryButton")
        self.download_btn.setFixedHeight(CONTROL_HEIGHT)
        self.download_btn.setMinimumWidth(136)
        self.download_btn.clicked.connect(self._on_download_clicked)

        action_row.addWidget(self.reset_stage_btn)
        action_row.addWidget(self.batch_btn)
        action_row.addWidget(self.goto_downloads_btn)
        action_row.addStretch()
        action_row.addWidget(self.cancel_btn)
        action_row.addWidget(self.download_btn)
        m_layout.addLayout(action_row)

        sw_layout.addWidget(media_card)
        sw_layout.addStretch()
        self.stage_stack.addWidget(studio_wrapper)
        layout.addWidget(self.stage_stack, stretch=1)

        # Collapsible log drawer
        self.log_output = QPlainTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.setMaximumBlockCount(400)
        self.log_output.setMaximumHeight(110)
        self.log_output.setPlaceholderText("运行日志...")
        self.log_output.setVisible(False)
        layout.addWidget(self.log_output)

        # 3. Clean Footer Bar
        footer = QFrame()
        footer.setObjectName("footerBar")
        footer.setFixedHeight(40)
        f_layout = QHBoxLayout(footer)
        f_layout.setContentsMargins(4, 4, 4, 0)
        f_layout.setSpacing(10)

        self.footer_dir_label = QLabel("保存至：~/Downloads")
        self.footer_dir_label.setObjectName("metaText")

        change_dir_btn = QPushButton("更改目录")
        change_dir_btn.setObjectName("ghostButton")
        change_dir_btn.clicked.connect(self._settings.browse_output_dir)

        open_dir_btn = QPushButton("打开目录")
        open_dir_btn.setObjectName("ghostButton")
        open_dir_btn.clicked.connect(self._settings.open_output_dir)

        self.toggle_log_btn = QPushButton("运行日志 ▾")
        self.toggle_log_btn.setObjectName("ghostButton")
        self.toggle_log_btn.clicked.connect(self._on_toggle_log_drawer)

        f_layout.addWidget(self.footer_dir_label)
        f_layout.addWidget(change_dir_btn)
        f_layout.addWidget(open_dir_btn)
        f_layout.addStretch()
        f_layout.addWidget(self.toggle_log_btn)
        layout.addWidget(footer)

        self._manager.task_updated.connect(self._on_manager_task_updated)

    def apply_theme(self, theme: ThemePalette) -> None:
        self.video_empty.apply_theme(theme)
        self.save_thumb_cb.apply_theme(theme)

    def _on_toggle_advanced(self) -> None:
        show = not self.adv_panel.isVisible()
        self.adv_panel.setVisible(show)
        self._sync_advanced_summary()

    def _reset_subtitle_lang_options(self, tracks: list) -> None:
        self.subtitle_lang_combo.clear()
        self.subtitle_lang_combo.addItem("双语推荐（中 + 英）", userData=["zh-Hans", "zh-CN", "zh-Hant", "zh", "en"])
        self.subtitle_lang_combo.addItem("所有可用人工字幕", userData=["all"])
        for track in tracks:
            self.subtitle_lang_combo.addItem(track.display_label(), userData=[track.lang])

    def _sync_advanced_summary(self) -> None:
        tags: list[str] = []
        sub_mode = str(self.subtitle_mode_combo.currentData() or "none")
        if sub_mode != "none":
            sub_map = {"external_srt": "外挂SRT", "external_vtt": "外挂VTT", "embed": "内嵌字幕"}
            tags.append(sub_map.get(sub_mode, "字幕"))
        if self.save_thumb_cb.isChecked():
            tags.append("封面")
        s_txt = self.clip_start_input.text().strip()
        e_txt = self.clip_end_input.text().strip()
        if s_txt or e_txt:
            tags.append(f"裁剪 {s_txt or '00:00'}-{e_txt or '结尾'}")
        arrow = "▴" if self.adv_panel.isVisible() else "▾"
        if tags:
            self.toggle_adv_btn.setText(f"进阶选项 · {' · '.join(tags)} {arrow}")
        else:
            self.toggle_adv_btn.setText(f"进阶选项（字幕 · 封面 · 裁剪）{arrow}")

    def set_container(self, container: str) -> None:
        for idx in range(self.container_combo.count()):
            if self.container_combo.itemData(idx) == container:
                self.container_combo.setCurrentIndex(idx)
                break

    def current_container(self) -> str:
        return str(self.container_combo.currentData() or "mp4")

    def sync_footer_dir(self, path_str: str) -> None:
        self.footer_dir_label.setText(f"保存至：{short_path(path_str)}")

    def append_log(self, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_output.appendPlainText(f"[{ts}] {message}")

    def show_clipboard_suggestion(self, url: str) -> None:
        self._pending_clipboard_url = url
        short_url = url if len(url) <= 68 else f"{url[:65]}..."
        self._clip_label.setText(f"检测到剪贴板链接：{short_url}")
        self._clip_banner.setVisible(True)

    def _hide_clipboard_banner(self) -> None:
        self._pending_clipboard_url = ""
        self._clip_banner.setVisible(False)

    def _on_clipboard_accept(self) -> None:
        url = self._pending_clipboard_url
        self._hide_clipboard_banner()
        if url:
            self.url_input.setText(url)
            self.parse_current_url()

    def _track_worker(self, worker: QThread) -> None:
        self._tracked_workers.add(worker)
        worker.finished.connect(lambda w=worker: self._release_worker(w))

    def _release_worker(self, worker: QThread) -> None:
        self._tracked_workers.discard(worker)
        worker.deleteLater()

    def shutdown(self) -> None:
        for w in list(self._tracked_workers):
            if w.isRunning():
                w.wait(1500)

    def _set_parsing_busy(self, parsing: bool) -> None:
        self.url_input.setEnabled(not parsing)
        self.paste_btn.setEnabled(not parsing)
        self.parse_btn.setEnabled(not parsing)
        self.quality_combo.setEnabled(not parsing)
        self.download_btn.setEnabled(not parsing)

    def _on_paste_clicked(self) -> None:
        text = QApplication.clipboard().text().strip()
        if text:
            self.url_input.setText(text)
            self.append_log("已从剪贴板粘贴链接。")

    def _on_reset_stage(self) -> None:
        self._current_video = None
        self._latest_task_id = None
        self.url_input.clear()
        self.clip_start_input.clear()
        self.clip_end_input.clear()
        self.subtitle_mode_combo.setCurrentIndex(0)
        self.save_thumb_cb.setChecked(False)
        self.open_playlist_btn.setVisible(False)
        self.cancel_btn.setEnabled(False)
        self.stage_stack.setCurrentIndex(0)

    def _on_toggle_log_drawer(self) -> None:
        show = not self.log_output.isVisible()
        self.log_output.setVisible(show)
        self.toggle_log_btn.setText("收起日志 ▴" if show else "运行日志 ▾")

    def parse_current_url(self) -> None:
        url = self.url_input.text().strip()
        if not url:
            QMessageBox.warning(self, "提示", "请先输入视频网页链接。")
            return
        auth = self._settings.current_auth_config()
        if not self._settings.validate_auth_before_run(auth):
            return
        self.settings_persist_requested.emit()
        self._hide_clipboard_banner()

        self.stage_stack.setCurrentIndex(1)
        self._set_parsing_busy(True)
        self.video_title_label.setText("正在解析视频信息...")
        self.thumbnail_label.setPixmap(QPixmap())
        self.thumbnail_label.setText("解析中...")
        self.status_label.setText("正在解析视频信息...")
        self.stats_label.setText("")
        self.progress_bar.setRange(0, 0)
        self.append_log(f"开始解析：{url}")

        self._parse_worker = ParseWorker(url, auth=auth, network=self._settings.current_network_config())
        self._track_worker(self._parse_worker)
        self._parse_worker.status_changed.connect(self._on_parse_status)
        self._parse_worker.parsed.connect(self._on_parse_success)
        self._parse_worker.failed.connect(self._on_parse_failed)
        self._parse_worker.start()

    def _on_parse_status(self, message: str) -> None:
        self.status_label.setText(message)
        self.append_log(message)

    def _on_parse_success(self, info: VideoInfo) -> None:
        self._current_video = info
        self._set_parsing_busy(False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)

        # Pure playlist / channel / collection URLs open the multi-select picker immediately.
        if info.playlist_info is not None and not info.formats:
            self.stage_stack.setCurrentIndex(0)
            self.append_log(f"解析到合集/播放列表：{info.playlist_info.title}（共 {len(info.playlist_info.entries)} 集）")
            self._open_playlist_picker(info.playlist_info)
            return

        self.stage_stack.setCurrentIndex(1)
        self.status_label.setText("解析完成，可直接点击「加入下载」")

        self.video_title_label.setText(info.title)
        self.source_pill.setText(f"来源：{info.extractor}")
        self.uploader_pill.setText(f"作者：{info.uploader[:22]}")
        self.duration_pill.setText(f"时长：{info.human_duration}")
        self.formats_pill.setText(f"可选流：{len(info.formats)}")

        if info.playlist_info is not None:
            self.open_playlist_btn.setText(f"展开合集选集 ({len(info.playlist_info.entries)} 集)...")
            self.open_playlist_btn.setVisible(True)
        elif info.has_playlist:
            self.open_playlist_btn.setText("展开所属播放列表...")
            self.open_playlist_btn.setVisible(True)
        else:
            self.open_playlist_btn.setVisible(False)

        self.quality_combo.clear()
        self.quality_combo.addItem("自动选择最佳画质（推荐）", userData=None)
        for fmt in info.formats:
            self.quality_combo.addItem(fmt.display_label(), userData=fmt)

        self._reset_subtitle_lang_options(info.subtitles)
        sub_note = f"，{len(info.subtitles)} 条字幕轨" if info.subtitles else ""
        self.append_log(f"解析成功：{info.title}（{len(info.formats)} 个可选流{sub_note}，引擎：{info.extractor}）")

        self.thumbnail_label.setPixmap(QPixmap())
        self.thumbnail_label.setText("加载封面...")
        if info.thumbnail_url:
            self._thumbnail_worker = ThumbnailWorker(
                info.thumbnail_url,
                referer=info.url,
                proxy=self._settings.current_proxy(),
            )
            self._track_worker(self._thumbnail_worker)
            self._thumbnail_worker.loaded.connect(self._on_thumbnail_loaded)
            self._thumbnail_worker.failed.connect(lambda: self.thumbnail_label.setText("封面加载失败"))
            self._thumbnail_worker.start()
        else:
            self.thumbnail_label.setText("无封面")

    def _on_parse_failed(self, error_msg: str) -> None:
        self._set_parsing_busy(False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.status_label.setText("解析失败")
        if self._current_video is None:
            self.stage_stack.setCurrentIndex(0)
        self.append_log(f"解析失败：{error_msg}")

        url = self.url_input.text().strip()
        if url and needs_browser_auth_assist(error_msg):
            dlg = AuthAssistDialog(url, error_msg, self)
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.use_chrome_retry:
                self._settings.enable_chrome_cookies()
                self.append_log("已切换为复用 Chrome Cookies，正在重新解析...")
                self.parse_current_url()
            return

        QMessageBox.critical(self, "解析失败", f"无法解析该链接：\n{format_user_error(error_msg)}")

    def _on_open_playlist_clicked(self) -> None:
        if self._current_video and self._current_video.playlist_info is not None:
            self._open_playlist_picker(self._current_video.playlist_info)
            return
        url = self.url_input.text().strip()
        if not url:
            return
        auth = self._settings.current_auth_config()
        if not self._settings.validate_auth_before_run(auth):
            return
        self._set_parsing_busy(True)
        self.progress_bar.setRange(0, 0)
        self.status_label.setText("正在展开所属播放列表...")
        self._playlist_worker = PlaylistParseWorker(url, auth=auth, network=self._settings.current_network_config())
        self._track_worker(self._playlist_worker)
        self._playlist_worker.status_changed.connect(self._on_parse_status)
        self._playlist_worker.parsed.connect(self._on_playlist_expanded)
        self._playlist_worker.failed.connect(self._on_playlist_failed)
        self._playlist_worker.start()

    def _on_playlist_expanded(self, playlist: PlaylistInfo) -> None:
        self._set_parsing_busy(False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.status_label.setText(f"已展开播放列表（共 {len(playlist.entries)} 集）")
        if self._current_video is not None:
            self._current_video.playlist_info = playlist
        self._open_playlist_picker(playlist)

    def _on_playlist_failed(self, error_msg: str) -> None:
        self._set_parsing_busy(False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.status_label.setText("播放列表展开失败")
        QMessageBox.warning(self, "无法展开播放列表", format_user_error(error_msg))

    def _open_playlist_picker(self, playlist: PlaylistInfo) -> None:
        dlg = PlaylistPickerDialog(playlist, default_container=self.current_container(), parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        entries = dlg.selected_entries()
        if not entries:
            return
        auth = self._settings.current_auth_config()
        if not self._settings.validate_auth_before_run(auth):
            return
        self.settings_persist_requested.emit()

        container = dlg.selected_container()
        sub_mode = dlg.selected_subtitle_mode()
        sub_langs = list(self.subtitle_lang_combo.currentData() or ["zh-Hans", "zh-CN", "zh-Hant", "zh", "en"])
        output_dir = self._settings.current_output_dir()
        network = self._settings.current_network_config()
        media_type = "audio" if container in {"mp3", "m4a"} else "video"
        save_thumb = self.save_thumb_cb.isChecked()

        batch_items: list[tuple[str, str, str, DownloadRequest]] = []
        for entry in entries:
            req = DownloadRequest(
                url=entry.url,
                output_dir=output_dir,
                format_selector=build_format_selector(None, container),
                merge_output_format=container,
                auth=auth,
                network=network,
                subtitle_mode=sub_mode,
                subtitle_langs=sub_langs,
                download_thumbnail=save_thumb,
            )
            batch_items.append((f"P{entry.index:02d} · {entry.title}", entry.url, media_type, req))

        self._manager.enqueue_batch(batch_items)
        self.open_downloads_requested.emit()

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

    def _on_download_clicked(self) -> None:
        url = self.url_input.text().strip()
        if not url:
            QMessageBox.warning(self, "提示", "请先输入视频网页链接。")
            return
        auth = self._settings.current_auth_config()
        if not self._settings.validate_auth_before_run(auth):
            return
        self.settings_persist_requested.emit()

        selected_format: VideoFormat | None = self.quality_combo.currentData()
        container = self.current_container()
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

        max_dur = self._current_video.duration if (self._current_video and self._current_video.url == url) else None
        try:
            clip_start, clip_end = validate_clip_range(
                self.clip_start_input.text(),
                self.clip_end_input.text(),
                max_duration=max_dur,
            )
        except ValueError as exc:
            QMessageBox.warning(self, "裁剪时间格式有误", str(exc))
            return

        sub_mode = str(self.subtitle_mode_combo.currentData() or "none")
        sub_langs = list(self.subtitle_lang_combo.currentData() or ["zh-Hans", "zh-CN", "zh-Hant", "zh", "en"])
        save_thumb = self.save_thumb_cb.isChecked()
        thumb_url = (
            self._current_video.thumbnail_url
            if (self._current_video and self._current_video.url == url)
            else None
        )

        request = DownloadRequest(
            url=url,
            output_dir=self._settings.current_output_dir(),
            format_selector="best" if direct_url else build_format_selector(selected_format, container),
            merge_output_format=container,
            auth=auth,
            network=self._settings.current_network_config(),
            direct_url=direct_url,
            referer=referer,
            subtitle_mode=sub_mode,
            subtitle_langs=sub_langs,
            download_thumbnail=save_thumb,
            thumbnail_url=thumb_url,
            clip_start=clip_start,
            clip_end=clip_end,
        )
        title = self._current_video.title if (self._current_video and self._current_video.url == url) else url[:60]
        media_type = "audio" if container in {"mp3", "m4a"} else "video"
        task = self._manager.enqueue_single(title=title, url=url, media_type=media_type, request=request)
        self._latest_task_id = task.task_id
        self.cancel_btn.setEnabled(True)
        self.status_label.setText("已加入下载队列（支持继续解析其他链接）")

    def _on_cancel_latest(self) -> None:
        if self._latest_task_id:
            self._manager.cancel_task(self._latest_task_id)
            self.cancel_btn.setEnabled(False)

    def _on_batch_queue_clicked(self) -> None:
        dlg = BatchQueueDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        urls = dlg.urls()
        if not urls:
            QMessageBox.warning(self, "提示", "未检测到有效的 http/https 链接。")
            return
        auth = self._settings.current_auth_config()
        if not self._settings.validate_auth_before_run(auth):
            return
        self.settings_persist_requested.emit()

        container = self.current_container()
        output_dir = self._settings.current_output_dir()
        network = self._settings.current_network_config()
        media_type = "audio" if container in {"mp3", "m4a"} else "video"

        batch_items: list[tuple[str, str, str, DownloadRequest]] = []
        for idx, u in enumerate(urls, start=1):
            req = DownloadRequest(
                url=u,
                output_dir=output_dir,
                format_selector=build_format_selector(None, container),
                merge_output_format=container,
                auth=auth,
                network=network,
            )
            batch_items.append((f"队列任务 #{idx} · {u[:48]}", u, media_type, req))

        self._manager.enqueue_batch(batch_items)
        self.open_downloads_requested.emit()

    def _on_manager_task_updated(self, task_id: str) -> None:
        if task_id != self._latest_task_id:
            return
        task = self._manager.get_task(task_id)
        if task is None:
            return
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(int(task.percent))
        if task.status == "downloading":
            self.status_label.setText(f"正在下载... {task.percent:.1f}%")
            self.stats_label.setText(task.stats_text)
            self.cancel_btn.setEnabled(True)
        elif task.status == "queued":
            self.status_label.setText(task.stats_text or "排队等待中...")
            self.stats_label.setText("")
            self.cancel_btn.setEnabled(True)
        elif task.status == "done":
            self.status_label.setText("下载完成")
            self.stats_label.setText("")
            self.cancel_btn.setEnabled(False)
        elif task.status == "cancelled":
            self.status_label.setText("下载已取消")
            self.stats_label.setText("")
            self.cancel_btn.setEnabled(False)
        elif task.status == "failed":
            self.status_label.setText("下载失败")
            self.stats_label.setText("")
            self.cancel_btn.setEnabled(False)
