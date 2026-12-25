"""Page 4: Settings (Theme, Storage, Concurrency, Auto-Retry, Clipboard Watch, Auth & Proxy)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QButtonGroup,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from video_downloader import __version__
from video_downloader.downloader import has_curl_cffi, resolve_ffmpeg_path
from video_downloader.models import AuthConfig, NetworkConfig
from video_downloader.settings import AppSettings
from video_downloader.sniffer import find_system_chromium
from video_downloader.ui.dialogs import CONTROL_HEIGHT, make_swatch_icon, reveal_in_finder
from video_downloader.ui.styles import THEMES, ThemePalette
from video_downloader.ui.widgets import CleanComboBox, PillStepper, ToggleSwitch
from video_downloader.updater import DEFAULT_GITHUB_REPO


class SettingsPage(QScrollArea):
    """Unified Settings page exposing appearance, engine concurrency, clipboard watch, and network options."""

    theme_selected = Signal(str)
    output_dir_changed = Signal(str)
    settings_saved = Signal()
    max_concurrent_changed = Signal(int)
    auto_retry_changed = Signal(bool)
    watch_clipboard_changed = Signal(bool)
    minimize_to_tray_changed = Signal(bool)
    show_drop_floating_changed = Signal(bool)
    check_updates_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setStyleSheet("QScrollArea { background: transparent; }")

        container = QWidget()
        container.setObjectName("scrollContent")
        container.setStyleSheet("QWidget#scrollContent { background: transparent; }")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(14)

        header = QVBoxLayout()
        header.setSpacing(2)
        title = QLabel("设置")
        title.setObjectName("pageTitle")
        sub = QLabel("自定义外观主题、并发任务与断点重试、剪贴板监听、登录态与网络代理")
        sub.setObjectName("subtitle")
        header.addWidget(title)
        header.addWidget(sub)
        layout.addLayout(header)

        # Card 1: Theme Switcher
        theme_card = self._make_card()
        t_layout = QVBoxLayout(theme_card)
        t_layout.setContentsMargins(18, 16, 18, 16)
        t_layout.setSpacing(10)

        t_title = QLabel("外观与主题风格")
        t_title.setObjectName("sectionTitle")
        t_layout.addWidget(t_title)

        self._theme_group = QButtonGroup(self)
        self._theme_group.setExclusive(True)
        self._theme_chips: dict[str, QPushButton] = {}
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
            chip.setIcon(make_swatch_icon(palette.bg, palette.accent))
            chip.setIconSize(QSize(18, 18))
            chip.setCheckable(True)
            chip.setFixedHeight(42)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda _c=False, k=key: self.theme_selected.emit(k))
            self._theme_group.addButton(chip)
            self._theme_chips[key] = chip
            theme_row.addWidget(chip, stretch=1)
        t_layout.addLayout(theme_row)
        layout.addWidget(theme_card)

        # Card 2: Storage, Concurrency & Automation
        storage_card = self._make_card()
        s_grid = QGridLayout(storage_card)
        s_grid.setContentsMargins(18, 16, 18, 16)
        s_grid.setHorizontalSpacing(14)
        s_grid.setVerticalSpacing(14)

        dir_label = QLabel("默认保存目录")
        dir_label.setObjectName("sectionTitle")
        dir_label.setMinimumWidth(112)
        self.output_dir_input = QLineEdit(str(Path.home() / "Downloads"))
        self.output_dir_input.setFixedHeight(CONTROL_HEIGHT)
        self.output_dir_input.textChanged.connect(self.output_dir_changed.emit)

        browse_btn = QPushButton("选择目录")
        browse_btn.setFixedHeight(CONTROL_HEIGHT)
        browse_btn.setMinimumWidth(88)
        browse_btn.clicked.connect(self.browse_output_dir)

        open_dir_btn = QPushButton("打开目录")
        open_dir_btn.setFixedHeight(CONTROL_HEIGHT)
        open_dir_btn.setMinimumWidth(88)
        open_dir_btn.clicked.connect(self.open_output_dir)

        max_dl_label = QLabel("同时下载任务数")
        max_dl_label.setObjectName("sectionTitle")
        self.max_concurrent_stepper = PillStepper(minimum=1, maximum=3, value=2, suffix=" 任务")
        self.max_concurrent_stepper.valueChanged.connect(self.max_concurrent_changed.emit)
        max_dl_hint = QLabel("下载列表同时进行的视频/音频任务数量（1~3 任务）")
        max_dl_hint.setObjectName("subtitle")
        max_dl_hint.setWordWrap(True)

        conc_label = QLabel("单任务分片线程")
        conc_label.setObjectName("sectionTitle")
        self.concurrency_stepper = PillStepper(minimum=1, maximum=16, value=6, suffix=" 线程")
        conc_hint = QLabel("作用于单条视频分片加速与批量图片保存（建议 4~8 线程）")
        conc_hint.setObjectName("subtitle")
        conc_hint.setWordWrap(True)

        retry_label = QLabel("失败自动重试")
        retry_label.setObjectName("sectionTitle")
        self.auto_retry_cb = ToggleSwitch("遇到超时、429 限流或连接中断时自动断点续传重试 1 次", checked=True)
        self.auto_retry_cb.toggled.connect(self.auto_retry_changed.emit)

        clip_label = QLabel("剪贴板监听")
        clip_label.setObjectName("sectionTitle")
        self.watch_clipboard_cb = ToggleSwitch("复制网页链接后在视频页顶部弹出轻提示（不抢占焦点）", checked=False)
        self.watch_clipboard_cb.toggled.connect(self.watch_clipboard_changed.emit)

        sniffer_label = QLabel("动态页面嗅探")
        sniffer_label.setObjectName("sectionTitle")
        self.dynamic_sniffer_cb = ToggleSwitch(
            "遇到 JS 动态渲染网页时，通过轻量 CDP 调用本机 Chrome 嗅探媒体流与懒加载图片",
            checked=True,
        )

        tray_label = QLabel("菜单栏常驻")
        tray_label.setObjectName("sectionTitle")
        self.minimize_to_tray_cb = ToggleSwitch(
            "关闭主窗口时最小化到顶部菜单栏/托盘继续后台下载（托盘菜单可彻底退出）",
            checked=False,
        )
        self.minimize_to_tray_cb.toggled.connect(self.minimize_to_tray_changed.emit)

        drop_label = QLabel("悬浮拖拽球")
        drop_label.setObjectName("sectionTitle")
        self.show_drop_floating_cb = ToggleSwitch(
            "显示置顶桌面悬浮拖拽球，从浏览器拖入链接即可后台静默进队下载",
            checked=False,
        )
        self.show_drop_floating_cb.toggled.connect(self.show_drop_floating_changed.emit)

        s_grid.addWidget(dir_label, 0, 0)
        s_grid.addWidget(self.output_dir_input, 0, 1)
        s_grid.addWidget(browse_btn, 0, 2)
        s_grid.addWidget(open_dir_btn, 0, 3)

        s_grid.addWidget(max_dl_label, 1, 0)
        max_dl_row = QHBoxLayout()
        max_dl_row.setSpacing(12)
        max_dl_row.addWidget(self.max_concurrent_stepper)
        max_dl_row.addWidget(max_dl_hint, stretch=1)
        s_grid.addLayout(max_dl_row, 1, 1, 1, 3)

        s_grid.addWidget(conc_label, 2, 0)
        conc_row = QHBoxLayout()
        conc_row.setSpacing(12)
        conc_row.addWidget(self.concurrency_stepper)
        conc_row.addWidget(conc_hint, stretch=1)
        s_grid.addLayout(conc_row, 2, 1, 1, 3)

        s_grid.addWidget(retry_label, 3, 0)
        s_grid.addWidget(self.auto_retry_cb, 3, 1, 1, 3)

        s_grid.addWidget(clip_label, 4, 0)
        s_grid.addWidget(self.watch_clipboard_cb, 4, 1, 1, 3)

        s_grid.addWidget(sniffer_label, 5, 0)
        s_grid.addWidget(self.dynamic_sniffer_cb, 5, 1, 1, 3)

        s_grid.addWidget(tray_label, 6, 0)
        s_grid.addWidget(self.minimize_to_tray_cb, 6, 1, 1, 3)

        s_grid.addWidget(drop_label, 7, 0)
        s_grid.addWidget(self.show_drop_floating_cb, 7, 1, 1, 3)
        s_grid.setColumnStretch(1, 1)
        layout.addWidget(storage_card)

        # Card 3: Network & Auth
        net_card = self._make_card()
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
        self.auth_combo.currentIndexChanged.connect(self._update_cookie_row_visibility)

        self.cookie_file_label = QLabel("Cookies 文件")
        self.cookie_file_label.setObjectName("sectionTitle")
        self.cookie_file_input = QLineEdit()
        self.cookie_file_input.setFixedHeight(CONTROL_HEIGHT)
        self.cookie_file_input.setPlaceholderText("选择导出的 Netscape 格式 cookies.txt 文件")
        self.cookie_browse_btn = QPushButton("选择文件")
        self.cookie_browse_btn.setFixedHeight(CONTROL_HEIGHT)
        self.cookie_browse_btn.setMinimumWidth(92)
        self.cookie_browse_btn.clicked.connect(self._browse_cookie_file)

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

        # Card 4: About & In-App Update Check
        about_card = self._make_card()
        about_row = QHBoxLayout(about_card)
        about_row.setContentsMargins(18, 14, 18, 14)
        about_row.setSpacing(10)

        about_col = QVBoxLayout()
        about_col.setSpacing(2)
        ver_title = QLabel(f"MediaVault v{__version__}")
        ver_title.setObjectName("sectionTitle")
        self.update_status_lbl = QLabel(f"开源仓库：{DEFAULT_GITHUB_REPO}")
        self.update_status_lbl.setObjectName("subtitle")
        about_col.addWidget(ver_title)
        about_col.addWidget(self.update_status_lbl)

        self.check_update_btn = QPushButton("检查更新")
        self.check_update_btn.setFixedHeight(CONTROL_HEIGHT)
        self.check_update_btn.setMinimumWidth(96)
        self.check_update_btn.clicked.connect(self.check_updates_requested.emit)

        repo_btn = QPushButton("GitHub Releases")
        repo_btn.setFixedHeight(CONTROL_HEIGHT)
        repo_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(f"https://github.com/{DEFAULT_GITHUB_REPO}/releases"))
        )

        about_row.addLayout(about_col, stretch=1)
        about_row.addWidget(repo_btn)
        about_row.addWidget(self.check_update_btn)
        layout.addWidget(about_card)

        save_row = QHBoxLayout()
        save_row.addStretch()
        save_btn = QPushButton("保存设置")
        save_btn.setObjectName("primaryButton")
        save_btn.setFixedHeight(CONTROL_HEIGHT)
        save_btn.setMinimumWidth(116)
        save_btn.clicked.connect(self._on_save_clicked)
        save_row.addWidget(save_btn)
        layout.addLayout(save_row)
        layout.addStretch()

        self._update_cookie_row_visibility()
        self.setWidget(container)

    @staticmethod
    def _make_card() -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        return card

    def apply_theme(self, theme: ThemePalette) -> None:
        chip = self._theme_chips.get(theme.key)
        if chip is not None:
            chip.setChecked(True)
        self.auto_retry_cb.apply_theme(theme)
        self.watch_clipboard_cb.apply_theme(theme)
        self.dynamic_sniffer_cb.apply_theme(theme)
        self.minimize_to_tray_cb.apply_theme(theme)
        self.show_drop_floating_cb.apply_theme(theme)

    def load_from_settings(self, settings: AppSettings) -> None:
        self.output_dir_input.setText(settings.output_dir)
        self.proxy_input.setText(settings.proxy)
        self.cookie_file_input.setText(settings.cookie_file)
        self.max_concurrent_stepper.setValue(settings.max_concurrent_downloads)
        self.concurrency_stepper.setValue(settings.concurrent_fragments)
        self.auto_retry_cb.setChecked(settings.auto_retry_once)
        self.watch_clipboard_cb.setChecked(settings.watch_clipboard)
        self.minimize_to_tray_cb.setChecked(settings.minimize_to_tray)
        self.show_drop_floating_cb.setChecked(settings.show_drop_floating)
        self.dynamic_sniffer_cb.setChecked(settings.enable_dynamic_sniffer)

        target_auth = (settings.auth_mode, settings.auth_browser)
        for idx in range(self.auth_combo.count()):
            if self.auth_combo.itemData(idx) == target_auth:
                self.auth_combo.setCurrentIndex(idx)
                break
        self._update_cookie_row_visibility()

    def current_output_dir(self) -> Path:
        return Path(self.output_dir_input.text().strip() or str(Path.home() / "Downloads"))

    def current_proxy(self) -> str:
        return self.proxy_input.text().strip()

    def current_auth_config(self) -> AuthConfig:
        mode, browser = self.auth_combo.currentData() or ("none", "")
        if mode == "browser":
            return AuthConfig(mode="browser", browser=browser)
        if mode == "file":
            raw_path = self.cookie_file_input.text().strip()
            return AuthConfig(mode="file", cookie_file=Path(raw_path) if raw_path else None)
        return AuthConfig(mode="none")

    def enable_chrome_cookies(self) -> None:
        """Switch authentication mode to Chrome browser cookies and persist settings."""
        for idx in range(self.auth_combo.count()):
            if self.auth_combo.itemData(idx) == ("browser", "chrome"):
                self.auth_combo.setCurrentIndex(idx)
                break
        self._update_cookie_row_visibility()
        self.settings_saved.emit()

    def current_network_config(self) -> NetworkConfig:
        return NetworkConfig(
            proxy=self.current_proxy(),
            concurrent_fragments=self.concurrency_stepper.value(),
            enable_dynamic_sniffer=self.dynamic_sniffer_cb.isChecked(),
        )

    def validate_auth_before_run(self, auth: AuthConfig) -> bool:
        if auth.mode == "file" and (not auth.cookie_file or not auth.cookie_file.exists()):
            QMessageBox.warning(self, "提示", "请先在「设置」中选择一个有效的 cookies.txt 文件。")
            return False
        return True

    def check_environment(self) -> str | None:
        ffmpeg_path = resolve_ffmpeg_path()
        if ffmpeg_path:
            self.env_ffmpeg_pill.setText("ffmpeg：已就绪")
            self.env_ffmpeg_pill.setObjectName("statusOkPill")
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
        return ffmpeg_path

    def browse_output_dir(self) -> None:
        current = self.output_dir_input.text().strip() or str(Path.home() / "Downloads")
        chosen = QFileDialog.getExistingDirectory(self, "选择保存目录", current)
        if chosen:
            self.output_dir_input.setText(chosen)
            self.settings_saved.emit()

    def open_output_dir(self) -> None:
        target = self.current_output_dir().expanduser()
        target.mkdir(parents=True, exist_ok=True)
        reveal_in_finder(str(target))

    def _update_cookie_row_visibility(self) -> None:
        mode, _ = self.auth_combo.currentData() or ("none", "")
        visible = mode == "file"
        self.cookie_file_label.setVisible(visible)
        self.cookie_file_input.setVisible(visible)
        self.cookie_browse_btn.setVisible(visible)

    def _browse_cookie_file(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "选择 cookies.txt 文件",
            str(Path.home()),
            "Cookies 文件 (*.txt);;所有文件 (*)",
        )
        if chosen:
            self.cookie_file_input.setText(chosen)

    def _on_save_clicked(self) -> None:
        self.settings_saved.emit()
        QMessageBox.information(self, "已保存", "设置已保存并立即生效。")
