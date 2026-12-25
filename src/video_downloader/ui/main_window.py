"""Slim top-level shell window for MediaVault v1.2.0."""

from __future__ import annotations

from urllib.parse import urlparse

from PySide6.QtCore import QSize, Qt, QThread, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QDragEnterEvent, QDropEvent, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from video_downloader import __version__
from video_downloader.download_manager import DownloadManager
from video_downloader.downloader import build_format_selector, needs_browser_auth_assist
from video_downloader.models import AuthConfig, DownloadRequest
from video_downloader.settings import AppSettings, load_settings, save_settings
from video_downloader.ui.dialogs import AuthAssistDialog, format_user_error, reveal_in_finder
from video_downloader.ui.downloads_page import DownloadsPage
from video_downloader.ui.icons import render_svg_icon
from video_downloader.ui.image_page import ImagePage
from video_downloader.ui.settings_page import SettingsPage
from video_downloader.ui.styles import build_app_stylesheet, get_theme, resolve_ui_asset
from video_downloader.ui.tray_drop import DropFloatingWidget, build_tray_icon, extract_dropped_urls
from video_downloader.ui.video_page import VideoPage
from video_downloader.updater import UpdateCheckResult
from video_downloader.workers import UpdateCheckWorker


class MainWindow(QMainWindow):
    """MediaVault v1.2.0 shell hosting sidebar, modular pages, system tray, drop target, and updater."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("MediaVault")
        self.setAcceptDrops(True)
        self._settings: AppSettings = load_settings()
        self._current_theme_key: str = self._settings.theme
        self._watch_clipboard: bool = self._settings.watch_clipboard
        self._minimize_to_tray: bool = self._settings.minimize_to_tray
        self._force_quit: bool = False
        self._last_seen_clipboard_url: str = ""
        self._tracked_workers: set[QThread] = set()

        self.resize(self._settings.window_width, self._settings.window_height)
        self.setMinimumSize(860, 660)

        icon_path = resolve_ui_asset("app_icon.png")
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))

        self._nav_buttons: list[tuple[QPushButton, str]] = []
        self._tray_icon: QSystemTrayIcon | None = None
        self._tray_status_action: QAction | None = None
        self._tray_float_action: QAction | None = None

        self.download_manager = DownloadManager(
            max_concurrent_downloads=self._settings.max_concurrent_downloads,
            auto_retry_once=self._settings.auto_retry_once,
            parent=self,
        )

        self.drop_floating = DropFloatingWidget()
        self.drop_floating.urls_dropped.connect(self._on_urls_dropped)
        self.drop_floating.open_main_requested.connect(self._restore_from_tray)
        self.drop_floating.hide_requested.connect(lambda: self.settings_page.show_drop_floating_cb.setChecked(False))

        self._build_ui()
        self._setup_system_tray()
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

    def _setup_system_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(self)
        tray.setToolTip(f"MediaVault v{__version__}")
        menu = QMenu(self)

        show_act = menu.addAction("显示 MediaVault 主窗口")
        show_act.triggered.connect(self._restore_from_tray)

        clip_act = menu.addAction("从剪贴板静默加入下载")
        clip_act.triggered.connect(self._enqueue_clipboard_silently)

        float_act = menu.addAction("显示悬浮拖拽球")
        float_act.setCheckable(True)
        float_act.toggled.connect(self._on_tray_float_toggled)
        self._tray_float_action = float_act

        menu.addSeparator()
        status_act = menu.addAction("当前进行中：0 条")
        status_act.setEnabled(False)
        self._tray_status_action = status_act

        menu.addSeparator()
        quit_act = menu.addAction("退出 MediaVault")
        quit_act.triggered.connect(self._quit_completely)

        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.setIcon(build_tray_icon(get_theme(self._current_theme_key)))
        tray.show()
        self._tray_icon = tray

    def _wire_signals(self) -> None:
        self.settings_page.theme_selected.connect(lambda key: self._apply_theme(key, persist=True))
        self.settings_page.output_dir_changed.connect(self.video_page.sync_footer_dir)
        self.settings_page.settings_saved.connect(self._persist_current_settings)
        self.settings_page.max_concurrent_changed.connect(self.download_manager.set_max_concurrent_downloads)
        self.settings_page.auto_retry_changed.connect(self.download_manager.set_auto_retry_once)
        self.settings_page.watch_clipboard_changed.connect(self._on_watch_clipboard_toggled)
        self.settings_page.minimize_to_tray_changed.connect(self._on_minimize_to_tray_toggled)
        self.settings_page.show_drop_floating_changed.connect(self._on_show_drop_floating_toggled)
        self.settings_page.check_updates_requested.connect(self._on_check_updates_clicked)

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
        if self._tray_status_action is not None:
            self._tray_status_action.setText(f"当前进行中：{active_cnt} 条")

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
        self.drop_floating.apply_theme(theme)
        if self._tray_icon is not None:
            self._tray_icon.setIcon(build_tray_icon(theme))
        if persist:
            self._persist_current_settings()

    def _apply_saved_settings(self) -> None:
        self.settings_page.load_from_settings(self._settings)
        self.video_page.set_container(self._settings.container)
        self.video_page.sync_footer_dir(self._settings.output_dir)
        self._on_show_drop_floating_toggled(self._settings.show_drop_floating)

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
            minimize_to_tray=self.settings_page.minimize_to_tray_cb.isChecked(),
            show_drop_floating=self.settings_page.show_drop_floating_cb.isChecked(),
            enable_dynamic_sniffer=self.settings_page.dynamic_sniffer_cb.isChecked(),
            theme=self._current_theme_key,
            window_width=self.width(),
            window_height=self.height(),
        )
        try:
            save_settings(self._settings)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Tray, Floating Drop Ball, MainWindow Drop & Dock Drop
    # ------------------------------------------------------------------
    def _on_minimize_to_tray_toggled(self, enabled: bool) -> None:
        self._minimize_to_tray = bool(enabled)

    def _on_show_drop_floating_toggled(self, enabled: bool) -> None:
        show = bool(enabled)
        if self._tray_float_action is not None:
            self._tray_float_action.blockSignals(True)
            self._tray_float_action.setChecked(show)
            self._tray_float_action.blockSignals(False)
        if show:
            if self.drop_floating.pos().isNull():
                screen = QApplication.primaryScreen()
                if screen is not None:
                    geo = screen.availableGeometry()
                    self.drop_floating.move(geo.right() - 168, geo.bottom() - 88)
            self.drop_floating.show()
        else:
            self.drop_floating.hide()

    def _on_tray_float_toggled(self, checked: bool) -> None:
        self.settings_page.show_drop_floating_cb.setChecked(checked)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in {QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick}:
            self._restore_from_tray()

    def _restore_from_tray(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()

    def _enqueue_clipboard_silently(self) -> None:
        text = (QApplication.clipboard().text() or "").strip()
        if text.startswith(("http://", "https://")):
            self.enqueue_dropped_url(text)
        elif self._tray_icon is not None:
            self._tray_icon.showMessage("MediaVault", "剪贴板中未检测到有效的 http/https 链接。", QSystemTrayIcon.MessageIcon.Information, 2500)

    def enqueue_dropped_url(self, url: str) -> None:
        """Silently enqueue a URL dropped onto the floating ball, Dock icon, or window."""
        self._on_urls_dropped([url])

    def _on_urls_dropped(self, urls: list[str]) -> None:
        if not urls:
            return
        container = self.video_page.current_container()
        output_dir = self.settings_page.current_output_dir()
        auth = self.settings_page.current_auth_config()
        network = self.settings_page.current_network_config()
        media_type = "audio" if container in {"mp3", "m4a"} else "video"

        if len(urls) == 1:
            u = urls[0]
            req = DownloadRequest(
                url=u,
                output_dir=output_dir,
                format_selector=build_format_selector(None, container),
                merge_output_format=container,
                auth=auth,
                network=network,
            )
            self.download_manager.enqueue_single(title=u[:56], url=u, media_type=media_type, request=req)
        else:
            batch = [
                (
                    f"拖入任务 #{idx} · {u[:44]}",
                    u,
                    media_type,
                    DownloadRequest(
                        url=u,
                        output_dir=output_dir,
                        format_selector=build_format_selector(None, container),
                        merge_output_format=container,
                        auth=auth,
                        network=network,
                    ),
                )
                for idx, u in enumerate(urls, start=1)
            ]
            self.download_manager.enqueue_batch(batch)

        if self._tray_icon is not None:
            self._tray_icon.showMessage(
                "MediaVault",
                f"已静默加入 {len(urls)} 条链接到并发下载队列。",
                QSystemTrayIcon.MessageIcon.Information,
                2500,
            )

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # type: ignore[override]
        if extract_dropped_urls(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:  # type: ignore[override]
        urls = extract_dropped_urls(event.mimeData())
        if urls:
            self._on_urls_dropped(urls)
            event.acceptProposedAction()
        else:
            event.ignore()

    # ------------------------------------------------------------------
    # In-App Update Check
    # ------------------------------------------------------------------
    def _track_worker(self, worker: QThread) -> None:
        self._tracked_workers.add(worker)
        worker.finished.connect(lambda w=worker: self._release_worker(w))

    def _release_worker(self, worker: QThread) -> None:
        self._tracked_workers.discard(worker)
        worker.deleteLater()

    def _on_check_updates_clicked(self) -> None:
        self.settings_page.check_update_btn.setEnabled(False)
        self.settings_page.check_update_btn.setText("检查中...")
        self.settings_page.update_status_lbl.setText("正在连接 GitHub Releases 检查新版本...")

        worker = UpdateCheckWorker(proxy=self.settings_page.current_proxy())
        self._track_worker(worker)
        worker.checked.connect(self._on_update_checked)
        worker.failed.connect(self._on_update_check_failed)
        worker.start()

    def _on_update_checked(self, result: UpdateCheckResult) -> None:
        self.settings_page.check_update_btn.setEnabled(True)
        self.settings_page.check_update_btn.setText("检查更新")
        if result.has_update:
            self.settings_page.update_status_lbl.setText(f"发现新版本 v{result.latest_version}！")
            notes_preview = f"\n\n更新摘要：\n{result.release_notes[:320]}" if result.release_notes else ""
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Information)
            box.setWindowTitle("发现新版本")
            box.setText(
                f"当前版本：v{result.current_version}\n"
                f"最新版本：v{result.latest_version}{notes_preview}"
            )
            dl_btn = box.addButton("前往下载新版本", QMessageBox.ButtonRole.AcceptRole)
            box.addButton("稍后再说", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() == dl_btn:
                QDesktopServices.openUrl(QUrl(result.download_url or result.release_url))
        else:
            self.settings_page.update_status_lbl.setText(f"当前已是最新版本（v{result.current_version}）")
            QMessageBox.information(self, "检查更新", f"当前 MediaVault v{result.current_version} 已是最新版本。")

    def _on_update_check_failed(self, error_msg: str) -> None:
        self.settings_page.check_update_btn.setEnabled(True)
        self.settings_page.check_update_btn.setText("检查更新")
        self.settings_page.update_status_lbl.setText("检查更新失败，请稍后重试或检查代理")
        QMessageBox.warning(self, "检查更新失败", f"无法连接 GitHub Releases：\n{error_msg}")

    # ------------------------------------------------------------------
    # Clipboard Watch & Download Outcome Dialogs
    # ------------------------------------------------------------------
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
        if not self.isVisible() and self._tray_icon is not None:
            self._tray_icon.showMessage("下载完成", filepath or "文件已保存完成。", QSystemTrayIcon.MessageIcon.Information, 3500)
            return
        if filepath:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Information)
            box.setWindowTitle("下载完成")
            box.setText(f"文件已保存到：\n{filepath}")
            reveal_btn = box.addButton("在文件夹中显示", QMessageBox.ButtonRole.ActionRole)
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
        if not self.isVisible() and self._tray_icon is not None:
            self._tray_icon.showMessage("下载失败", error_msg[:120], QSystemTrayIcon.MessageIcon.Warning, 4000)
            return
        QMessageBox.critical(self, "下载失败", f"下载过程中发生错误：\n{format_user_error(error_msg)}")

    def _on_batch_completed(self, done_cnt: int, failed_tasks: list) -> None:
        summary = f"批量队列完成：成功 {done_cnt} 条，失败 {len(failed_tasks)} 条。"
        if not self.isVisible() and self._tray_icon is not None:
            self._tray_icon.showMessage("批量下载完成", summary, QSystemTrayIcon.MessageIcon.Information, 4000)
            return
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

    def _quit_completely(self) -> None:
        self._force_quit = True
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._persist_current_settings()
        if self._minimize_to_tray and not self._force_quit and self._tray_icon is not None and self._tray_icon.isVisible():
            event.ignore()
            self.hide()
            self._tray_icon.showMessage(
                "MediaVault 仍在后台运行",
                "点击顶部菜单栏图标可随时重新打开窗口或彻底退出。",
                QSystemTrayIcon.MessageIcon.Information,
                2500,
            )
            return

        self.drop_floating.close()
        if self._tray_icon is not None:
            self._tray_icon.hide()
        self.download_manager.shutdown()
        self.video_page.shutdown()
        self.image_page.shutdown()
        for w in list(self._tracked_workers):
            if w.isRunning():
                w.wait(1500)
        super().closeEvent(event)
