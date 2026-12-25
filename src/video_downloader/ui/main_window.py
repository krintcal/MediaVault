"""Slim top-level shell window for MediaVault v1.0.0."""

from __future__ import annotations

from urllib.parse import urlparse

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from video_downloader import __version__
from video_downloader.download_manager import DownloadManager
from video_downloader.downloader import needs_browser_auth_assist
from video_downloader.models import AuthConfig
from video_downloader.settings import AppSettings, load_settings, save_settings
from video_downloader.ui.dialogs import AuthAssistDialog, format_user_error, reveal_in_finder
from video_downloader.ui.downloads_page import DownloadsPage
from video_downloader.ui.icons import render_svg_icon
from video_downloader.ui.image_page import ImagePage
from video_downloader.ui.settings_page import SettingsPage
from video_downloader.ui.styles import build_app_stylesheet, get_theme, resolve_ui_asset
from video_downloader.ui.video_page import VideoPage


class MainWindow(QMainWindow):
    """MediaVault v1.0.0 shell hosting sidebar navigation, modular pages, and DownloadManager."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("MediaVault")
        self._settings: AppSettings = load_settings()
        self._current_theme_key: str = self._settings.theme
        self._watch_clipboard: bool = self._settings.watch_clipboard
        self._last_seen_clipboard_url: str = ""

        self.resize(self._settings.window_width, self._settings.window_height)
        self.setMinimumSize(860, 660)

        icon_path = resolve_ui_asset("app_icon.png")
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))

        self._nav_buttons: list[tuple[QPushButton, str]] = []

        self.download_manager = DownloadManager(
            max_concurrent_downloads=self._settings.max_concurrent_downloads,
            auto_retry_once=self._settings.auto_retry_once,
            parent=self,
        )

        self._build_ui()
        self._wire_signals()
        self._apply_saved_settings()
        self._apply_theme(self._current_theme_key, persist=False)
        self.download_manager.load_initial_history()

        ffmpeg_path = self.settings_page.check_environment()
        if ffmpeg_path:
            self.video_page.append_log(f"已检测到 ffmpeg：{ffmpeg_path}")
        self.video_page.append_log(f"MediaVault v{__version__} 已就绪。")

        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.dataChanged.connect(self._on_clipboard_changed)

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)

        root = QHBoxLayout(central)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(16)

        root.addWidget(self._build_sidebar())

        self.settings_page = SettingsPage(self)
        self.video_page = VideoPage(self.settings_page, self.download_manager, self)
        self.image_page = ImagePage(self.settings_page, self.download_manager, self)
        self.downloads_page = DownloadsPage(self.download_manager, self)

        self.stack = QStackedWidget()
        self.stack.addWidget(self.video_page)
        self.stack.addWidget(self.image_page)
        self.stack.addWidget(self.downloads_page)
        self.stack.addWidget(self.settings_page)
        root.addWidget(self.stack, stretch=1)

        for btn in self.findChildren(QPushButton):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)

    def _build_sidebar(self) -> QFrame:
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(212)

        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(14, 18, 14, 16)
        layout.setSpacing(8)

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

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        for idx, (label, icon_key) in enumerate(
            [("视频抓取", "video"), ("图片嗅探", "image"), ("下载列表", "history")]
        ):
            btn = QPushButton(f"  {label}")
            btn.setObjectName("sidebarNav")
            btn.setCheckable(True)
            btn.setFixedHeight(40)
            btn.setIconSize(QSize(18, 18))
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

        settings_btn = QPushButton("  设置")
        settings_btn.setObjectName("sidebarNav")
        settings_btn.setCheckable(True)
        settings_btn.setFixedHeight(40)
        settings_btn.setIconSize(QSize(18, 18))
        self._nav_group.addButton(settings_btn, 3)
        self._nav_buttons.append((settings_btn, "settings"))
        layout.addWidget(settings_btn)

        self._nav_group.idClicked.connect(self._on_tab_changed)
        return sidebar

    def _wire_signals(self) -> None:
        self.settings_page.theme_selected.connect(lambda key: self._apply_theme(key, persist=True))
        self.settings_page.output_dir_changed.connect(self.video_page.sync_footer_dir)
        self.settings_page.settings_saved.connect(self._persist_current_settings)
        self.settings_page.max_concurrent_changed.connect(self.download_manager.set_max_concurrent_downloads)
        self.settings_page.auto_retry_changed.connect(self.download_manager.set_auto_retry_once)
        self.settings_page.watch_clipboard_changed.connect(self._on_watch_clipboard_toggled)

        self.video_page.open_downloads_requested.connect(lambda: self._switch_to_tab(2))
        self.video_page.settings_persist_requested.connect(self._persist_current_settings)
        self.image_page.settings_persist_requested.connect(self._persist_current_settings)

        self.download_manager.log_emitted.connect(self.video_page.append_log)
        self.download_manager.active_count_changed.connect(self._update_download_badge)
        self.download_manager.single_completed.connect(self._on_single_completed)
        self.download_manager.single_failed.connect(self._on_single_failed)
        self.download_manager.batch_completed.connect(self._on_batch_completed)

    def _switch_to_tab(self, index: int) -> None:
        btn = self._nav_group.button(index)
        if btn is not None:
            btn.setChecked(True)
        self._on_tab_changed(index)

    def _on_tab_changed(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self._refresh_sidebar_icons()
        if index == 1 and not self.image_page.url_input.text().strip() and self.video_page.url_input.text().strip():
            self.image_page.url_input.setText(self.video_page.url_input.text().strip())
        elif index == 2:
            self.downloads_page.rebuild()

    def _refresh_sidebar_icons(self) -> None:
        theme = get_theme(self._current_theme_key)
        for btn, icon_key in self._nav_buttons:
            color = theme.accent if btn.isChecked() else theme.text_muted
            btn.setIcon(render_svg_icon(icon_key, size=18, color=color))

    def _update_download_badge(self, active_cnt: int) -> None:
        dl_btn = self._nav_group.button(2)
        if dl_btn is not None:
            dl_btn.setText(f"  下载列表 ({active_cnt})" if active_cnt > 0 else "  下载列表")

    def _apply_theme(self, theme_key: str, persist: bool = True) -> None:
        theme = get_theme(theme_key)
        self._current_theme_key = theme.key
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_app_stylesheet(theme.key))
        self._refresh_sidebar_icons()
        self.video_page.apply_theme(theme)
        self.image_page.apply_theme(theme)
        self.downloads_page.apply_theme(theme)
        self.settings_page.apply_theme(theme)
        if persist:
            self._persist_current_settings()

    def _apply_saved_settings(self) -> None:
        self.settings_page.load_from_settings(self._settings)
        self.video_page.set_container(self._settings.container)
        self.video_page.sync_footer_dir(self._settings.output_dir)

    def _persist_current_settings(self) -> None:
        auth = self.settings_page.current_auth_config()
        self._settings = AppSettings(
            output_dir=str(self.settings_page.current_output_dir()),
            container=self.video_page.current_container(),
            auth_mode=auth.mode,
            auth_browser=auth.browser,
            cookie_file=str(auth.cookie_file) if auth.cookie_file else "",
            proxy=self.settings_page.current_proxy(),
            concurrent_fragments=self.settings_page.concurrency_stepper.value(),
            max_concurrent_downloads=self.settings_page.max_concurrent_stepper.value(),
            auto_retry_once=self.settings_page.auto_retry_cb.isChecked(),
            watch_clipboard=self.settings_page.watch_clipboard_cb.isChecked(),
            enable_dynamic_sniffer=self.settings_page.dynamic_sniffer_cb.isChecked(),
            theme=self._current_theme_key,
            window_width=self.width(),
            window_height=self.height(),
        )
        try:
            save_settings(self._settings)
        except Exception:
            pass

    def _on_watch_clipboard_toggled(self, enabled: bool) -> None:
        self._watch_clipboard = bool(enabled)
        if enabled:
            text = (QApplication.clipboard().text() or "").strip()
            self._last_seen_clipboard_url = text

    def _on_clipboard_changed(self) -> None:
        if not self._watch_clipboard:
            return
        text = (QApplication.clipboard().text() or "").strip()
        if not text or text == self._last_seen_clipboard_url or "\n" in text:
            return
        parsed = urlparse(text)
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            self._last_seen_clipboard_url = text
            self.video_page.show_clipboard_suggestion(text)

    def _on_single_completed(self, _task_id: str, filepath: str) -> None:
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

    def _on_single_failed(self, task_id: str, error_msg: str) -> None:
        task = self.download_manager.get_task(task_id)
        if task is not None and needs_browser_auth_assist(error_msg):
            dlg = AuthAssistDialog(task.url, error_msg, self)
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.use_chrome_retry:
                self.settings_page.enable_chrome_cookies()
                if task.request is not None:
                    task.request.auth = AuthConfig(mode="browser", browser="chrome")
                self.video_page.append_log("已切换为复用 Chrome Cookies，正在重试下载任务...")
                self.download_manager.retry_task(task_id)
            return
        QMessageBox.critical(self, "下载失败", f"下载过程中发生错误：\n{format_user_error(error_msg)}")

    def _on_batch_completed(self, done_cnt: int, failed_tasks: list) -> None:
        summary = f"批量队列完成：成功 {done_cnt} 条，失败 {len(failed_tasks)} 条。"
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

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._persist_current_settings()
        self.download_manager.shutdown()
        self.video_page.shutdown()
        self.image_page.shutdown()
        super().closeEvent(event)
