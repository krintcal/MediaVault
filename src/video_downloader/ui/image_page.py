"""Page 2: Image Discovery & Batch Save with viewport-driven lazy thumbnail loading."""

from __future__ import annotations

import uuid
from collections import OrderedDict
from datetime import datetime

from PySide6.QtCore import QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from video_downloader.download_manager import DownloadManager
from video_downloader.history import HistoryEntry, append_history
from video_downloader.models import DownloadTask, ImageBatchProgress, ImageItem, ImageScanResult
from video_downloader.ui.dialogs import (
    CONTROL_HEIGHT,
    ImagePreviewDialog,
    format_user_error,
    make_placeholder_icon,
    reveal_in_finder,
)
from video_downloader.ui.settings_page import SettingsPage
from video_downloader.ui.styles import ThemePalette, get_theme
from video_downloader.ui.widgets import CleanComboBox, EmptyStateWidget, ToggleSwitch
from video_downloader.workers import ImageDownloadWorker, ImageScanWorker, ImageThumbLoader, ThumbnailWorker

_THUMB_CACHE_MAX = 300


class ImagePage(QWidget):
    """Webpage image discovery gallery with viewport lazy-loading and async full-size preview."""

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
        self._theme_key = "obsidian"

        self._scan_result: ImageScanResult | None = None
        self._scan_worker: ImageScanWorker | None = None
        self._download_worker: ImageDownloadWorker | None = None
        self._active_task_id: str | None = None
        self._tracked_workers: set[QThread] = set()

        self._thumb_loader = ImageThumbLoader(max_workers=4, parent=self)
        self._thumb_loader.thumb_ready.connect(self._on_thumb_ready)

        self._gallery_items_by_url: dict[str, QListWidgetItem] = {}
        self._thumb_cache: OrderedDict[str, QIcon] = OrderedDict()
        self._raw_preview_cache: OrderedDict[str, bytes] = OrderedDict()

        # Debounce scroll/resize events before requesting newly visible thumbnails.
        self._lazy_timer = QTimer(self)
        self._lazy_timer.setSingleShot(True)
        self._lazy_timer.setInterval(120)
        self._lazy_timer.timeout.connect(self._request_visible_thumbnails)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        hero_bar = QFrame()
        hero_bar.setObjectName("heroBar")
        hero_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout(hero_bar)
        row.setContentsMargins(14, 12, 14, 12)
        row.setSpacing(10)

        self.url_input = QLineEdit()
        self.url_input.setFixedHeight(42)
        self.url_input.setPlaceholderText("粘贴任意包含图片的网页 URL（自动解析高清 srcset、懒加载及原图）...")
        self.url_input.returnPressed.connect(self._on_scan_clicked)

        self.paste_btn = QPushButton("粘贴")
        self.paste_btn.setFixedHeight(42)
        self.paste_btn.setMinimumWidth(68)
        self.paste_btn.clicked.connect(self._on_paste_clicked)

        self.scan_btn = QPushButton("检索图片")
        self.scan_btn.setObjectName("primaryButton")
        self.scan_btn.setFixedHeight(42)
        self.scan_btn.setMinimumWidth(104)
        self.scan_btn.clicked.connect(self._on_scan_clicked)

        row.addWidget(self.url_input, stretch=1)
        row.addWidget(self.paste_btn)
        row.addWidget(self.scan_btn)
        layout.addWidget(hero_bar)

        filter_bar = QWidget()
        filter_layout = QHBoxLayout(filter_bar)
        filter_layout.setContentsMargins(2, 2, 2, 2)
        filter_layout.setSpacing(10)

        self.ext_combo = CleanComboBox()
        self.ext_combo.setFixedHeight(34)
        self.ext_combo.setMinimumWidth(118)
        self.ext_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        for text, data in (
            ("全部格式", "all"),
            ("JPG", "jpg"),
            ("PNG", "png"),
            ("WebP", "webp"),
            ("GIF", "gif"),
            ("SVG", "svg"),
        ):
            self.ext_combo.addItem(text, userData=data)
        self.ext_combo.currentIndexChanged.connect(self._refresh_gallery)

        self.size_combo = CleanComboBox()
        self.size_combo.setFixedHeight(34)
        self.size_combo.setMinimumWidth(126)
        self.size_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        for text, min_px in (
            ("全部尺寸", 0),
            ("≥ 300px", 300),
            ("≥ 500px", 500),
            ("≥ 800px", 800),
            ("≥ 1200px", 1200),
        ):
            self.size_combo.addItem(text, userData=min_px)
        self.size_combo.currentIndexChanged.connect(self._refresh_gallery)

        self.filter_icons_cb = ToggleSwitch("过滤小图标", checked=True)
        self.filter_icons_cb.toggled.connect(self._refresh_gallery)

        self.select_all_btn = QPushButton("全选")
        self.select_all_btn.setFixedHeight(32)
        self.select_all_btn.clicked.connect(self._on_select_all)

        self.clear_sel_btn = QPushButton("取消全选")
        self.clear_sel_btn.setFixedHeight(32)
        self.clear_sel_btn.clicked.connect(self._on_clear_selection)

        self.count_pill = QLabel("已选 0 / 共 0 张")
        self.count_pill.setObjectName("badgePill")

        filter_layout.addWidget(self.ext_combo)
        filter_layout.addWidget(self.size_combo)
        filter_layout.addWidget(self.filter_icons_cb)
        filter_layout.addStretch()
        filter_layout.addWidget(self.count_pill)
        filter_layout.addWidget(self.select_all_btn)
        filter_layout.addWidget(self.clear_sel_btn)
        layout.addWidget(filter_bar)

        gallery_card = QFrame()
        gallery_card.setObjectName("card")
        g_layout = QVBoxLayout(gallery_card)
        g_layout.setContentsMargins(10, 10, 10, 10)

        self.gallery_stack = QStackedWidget()
        self.gallery_empty = EmptyStateWidget(
            "empty_gallery",
            "尚未检索网页图片",
            "粘贴网页链接并点击「检索图片」，即可在此随滚动懒加载缩略图并批量保存原图\n双击任意缩略图可异步查看大图预览",
        )
        self.gallery = QListWidget()
        self.gallery.setObjectName("imageGallery")
        self.gallery.setViewMode(QListWidget.ViewMode.IconMode)
        self.gallery.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.gallery.setMovement(QListWidget.Movement.Static)
        self.gallery.setIconSize(QSize(116, 82))
        self.gallery.setGridSize(QSize(148, 132))
        self.gallery.setWordWrap(True)
        self.gallery.setUniformItemSizes(True)
        self.gallery.itemChanged.connect(self._update_count_pill)
        self.gallery.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.gallery.verticalScrollBar().valueChanged.connect(self._schedule_visible_thumbnails)

        self.gallery_stack.addWidget(self.gallery_empty)
        self.gallery_stack.addWidget(self.gallery)
        g_layout.addWidget(self.gallery_stack)
        layout.addWidget(gallery_card, stretch=1)

        dl_card = QFrame()
        dl_card.setObjectName("card")
        dl_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        dl_layout = QVBoxLayout(dl_card)
        dl_layout.setContentsMargins(16, 12, 16, 12)
        dl_layout.setSpacing(8)

        status_row = QHBoxLayout()
        self.status_label = QLabel("准备就绪")
        self.status_label.setObjectName("sectionTitle")
        self.stats_label = QLabel("")
        self.stats_label.setObjectName("metaText")
        status_row.addWidget(self.status_label)
        status_row.addStretch()
        status_row.addWidget(self.stats_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        save_hint = QLabel("将按网页标题自动创建子文件夹保存至当前保存目录")
        save_hint.setObjectName("subtitle")
        btn_row.addWidget(save_hint)
        btn_row.addStretch()

        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.setObjectName("dangerButton")
        self.cancel_btn.setFixedHeight(CONTROL_HEIGHT)
        self.cancel_btn.setMinimumWidth(84)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._on_cancel_clicked)

        self.save_btn = QPushButton("批量保存选中图片")
        self.save_btn.setObjectName("primaryButton")
        self.save_btn.setFixedHeight(CONTROL_HEIGHT)
        self.save_btn.setMinimumWidth(148)
        self.save_btn.setEnabled(False)
        self.save_btn.clicked.connect(self._on_save_clicked)

        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.save_btn)

        dl_layout.addLayout(status_row)
        dl_layout.addWidget(self.progress_bar)
        dl_layout.addLayout(btn_row)
        layout.addWidget(dl_card)

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._schedule_visible_thumbnails()

    def apply_theme(self, theme: ThemePalette) -> None:
        self._theme_key = theme.key
        self.filter_icons_cb.apply_theme(theme)
        self.gallery_empty.apply_theme(theme)

    def _track_worker(self, worker: QThread) -> None:
        self._tracked_workers.add(worker)
        worker.finished.connect(lambda w=worker: self._release_worker(w))

    def _release_worker(self, worker: QThread) -> None:
        self._tracked_workers.discard(worker)
        worker.deleteLater()

    def shutdown(self) -> None:
        self._thumb_loader.shutdown()
        if self._download_worker and self._download_worker.isRunning():
            self._download_worker.cancel()
        for w in list(self._tracked_workers):
            if w.isRunning():
                w.wait(1500)

    def _set_busy(self, scanning: bool = False, saving: bool = False) -> None:
        busy = scanning or saving
        self.url_input.setEnabled(not busy)
        self.paste_btn.setEnabled(not busy)
        self.scan_btn.setEnabled(not busy)
        self.ext_combo.setEnabled(not busy)
        self.size_combo.setEnabled(not busy)
        self.filter_icons_cb.setEnabled(not busy)
        self.select_all_btn.setEnabled(not busy)
        self.clear_sel_btn.setEnabled(not busy)
        self.cancel_btn.setEnabled(saving)
        if busy:
            self.save_btn.setEnabled(False)
        else:
            self._update_count_pill()

    def _on_paste_clicked(self) -> None:
        text = QApplication.clipboard().text().strip()
        if text:
            self.url_input.setText(text)

    def _on_scan_clicked(self) -> None:
        url = self.url_input.text().strip()
        if not url:
            QMessageBox.warning(self, "提示", "请先输入要检索图片的网页链接。")
            return

        self._thumb_loader.reset()
        self.settings_persist_requested.emit()
        self._set_busy(scanning=True)
        self.progress_bar.setRange(0, 0)
        self.status_label.setText("正在检索网页图片...")
        self.stats_label.setText("")
        self.gallery.clear()
        self.gallery_stack.setCurrentIndex(0)
        self._gallery_items_by_url.clear()
        self._thumb_cache.clear()
        self._raw_preview_cache.clear()

        self._scan_worker = ImageScanWorker(url, network=self._settings.current_network_config())
        self._track_worker(self._scan_worker)
        self._scan_worker.status_changed.connect(self.status_label.setText)
        self._scan_worker.scanned.connect(self._on_scanned)
        self._scan_worker.failed.connect(self._on_scan_failed)
        self._scan_worker.start()

    def _on_scanned(self, result: ImageScanResult) -> None:
        self._scan_result = result
        self._set_busy(scanning=False, saving=False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.status_label.setText(
            f"检索完成（{result.source}）：共发现 {len(result.images)} 张图片（滚动自动懒加载，双击可预览大图）"
        )
        self.stats_label.setText(result.page_title[:36])
        self._refresh_gallery()

    def _on_scan_failed(self, error_msg: str) -> None:
        self._set_busy(scanning=False, saving=False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.status_label.setText("图片检索失败")
        QMessageBox.critical(self, "检索失败", f"无法检索网页图片：\n{format_user_error(error_msg)}")

    def _filtered_images(self) -> list[ImageItem]:
        if not self._scan_result:
            return []
        target_ext = str(self.ext_combo.currentData() or "all")
        min_px = int(self.size_combo.currentData() or 0)
        hide_icons = self.filter_icons_cb.isChecked()
        out: list[ImageItem] = []
        for img in self._scan_result.images:
            if hide_icons and img.is_likely_icon:
                continue
            if target_ext != "all" and img.ext != target_ext:
                continue
            if min_px > 0 and img.width is not None and img.height is not None:
                if max(img.width, img.height) < min_px:
                    continue
            out.append(img)
        return out

    def _refresh_gallery(self) -> None:
        self.gallery.blockSignals(True)
        self.gallery.clear()
        self._gallery_items_by_url.clear()

        theme = get_theme(self._theme_key)
        filtered = self._filtered_images()
        for img in filtered:
            dim_text = f" ({img.width}×{img.height})" if (img.width and img.height) else ""
            short_name = img.filename if len(img.filename) <= 16 else f"{img.filename[:13]}..."
            label = f"{short_name}\n{img.ext.upper()}{dim_text}"
            icon = self._thumb_cache.get(img.url) or make_placeholder_icon(
                img.ext.upper(), bg=theme.input_bg, fg=theme.text_muted
            )

            list_item = QListWidgetItem(icon, label)
            list_item.setFlags(list_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            list_item.setCheckState(Qt.CheckState.Checked)
            list_item.setToolTip(f"{img.filename}\n{img.url}")
            list_item.setData(Qt.ItemDataRole.UserRole, img)
            self.gallery.addItem(list_item)
            self._gallery_items_by_url[img.url] = list_item

        self.gallery.blockSignals(False)
        self.gallery_stack.setCurrentIndex(1 if filtered else 0)
        self._update_count_pill()
        if filtered:
            self._schedule_visible_thumbnails()

    def _schedule_visible_thumbnails(self) -> None:
        if self.gallery.count() > 0:
            self._lazy_timer.start()

    def _request_visible_thumbnails(self) -> None:
        """Identify items intersecting the viewport (+1 screen lookahead) and request missing thumbs."""
        count = self.gallery.count()
        if count == 0:
            return
        viewport_rect = self.gallery.viewport().rect()
        lookahead_rect = viewport_rect.adjusted(0, -140, 0, max(viewport_rect.height(), 400))

        needed: list[ImageItem] = []
        for idx in range(count):
            list_item = self.gallery.item(idx)
            if list_item is None:
                continue
            item_rect = self.gallery.visualItemRect(list_item)
            if not item_rect.intersects(lookahead_rect):
                continue
            img = list_item.data(Qt.ItemDataRole.UserRole)
            if isinstance(img, ImageItem) and img.url not in self._thumb_cache:
                needed.append(img)

        if needed:
            self._thumb_loader.request_items(needed, proxy=self._settings.current_proxy())

    def _on_thumb_ready(self, generation: int, url: str, raw_bytes: bytes) -> None:
        if generation != self._thumb_loader.generation:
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
        self._thumb_cache.move_to_end(url)
        while len(self._thumb_cache) > _THUMB_CACHE_MAX:
            self._thumb_cache.popitem(last=False)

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
        self._raw_preview_cache[url] = raw
        self._raw_preview_cache.move_to_end(url)
        while len(self._raw_preview_cache) > 6:
            self._raw_preview_cache.popitem(last=False)

    def _on_item_double_clicked(self, item: QListWidgetItem) -> None:
        img = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(img, ImageItem):
            return
        raw = self._raw_preview_cache.get(img.url)
        dlg = ImagePreviewDialog(img, raw, self)
        if raw is None:
            preview_worker = ThumbnailWorker(
                img.url,
                referer=img.referer,
                proxy=self._settings.current_proxy(),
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

    def _selected_images(self) -> list[ImageItem]:
        selected: list[ImageItem] = []
        for idx in range(self.gallery.count()):
            item = self.gallery.item(idx)
            if item and item.checkState() == Qt.CheckState.Checked:
                img = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(img, ImageItem):
                    selected.append(img)
        return selected

    def _update_count_pill(self) -> None:
        total = self.gallery.count()
        checked = len(self._selected_images())
        self.count_pill.setText(f"已选 {checked} / 共 {total} 张")
        self.save_btn.setEnabled(checked > 0 and not self.cancel_btn.isEnabled())

    def _on_select_all(self) -> None:
        self.gallery.blockSignals(True)
        for idx in range(self.gallery.count()):
            item = self.gallery.item(idx)
            if item:
                item.setCheckState(Qt.CheckState.Checked)
        self.gallery.blockSignals(False)
        self._update_count_pill()

    def _on_clear_selection(self) -> None:
        self.gallery.blockSignals(True)
        for idx in range(self.gallery.count()):
            item = self.gallery.item(idx)
            if item:
                item.setCheckState(Qt.CheckState.Unchecked)
        self.gallery.blockSignals(False)
        self._update_count_pill()

    def _on_save_clicked(self) -> None:
        selected = self._selected_images()
        if not selected:
            QMessageBox.warning(self, "提示", "请先勾选至少一张图片。")
            return

        output_dir = self._settings.current_output_dir()
        subfolder = self._scan_result.page_title if self._scan_result else "images"

        self._set_busy(saving=True)
        self.progress_bar.setRange(0, len(selected))
        self.progress_bar.setValue(0)
        self.status_label.setText(f"正在并发保存 {len(selected)} 张图片...")
        self.stats_label.setText("")

        img_task = DownloadTask(
            task_id=f"img_{uuid.uuid4().hex[:8]}",
            title=f"{subfolder}（{len(selected)} 张图片）",
            url=self._scan_result.page_url if self._scan_result else "",
            media_type="images",
            status="downloading",
            percent=0.0,
            stats_text=f"0 / {len(selected)} 张",
        )
        self._active_task_id = img_task.task_id
        self._manager.register_external_task(img_task, on_cancel=self._on_cancel_clicked)

        self._download_worker = ImageDownloadWorker(
            items=selected,
            output_dir=output_dir,
            subfolder_name=subfolder,
            network=self._settings.current_network_config(),
        )
        self._track_worker(self._download_worker)
        self._download_worker.progress.connect(self._on_batch_progress)
        self._download_worker.finished_ok.connect(self._on_batch_finished)
        self._download_worker.cancelled.connect(self._on_batch_cancelled)
        self._download_worker.failed.connect(self._on_batch_failed)
        self._download_worker.start()

    def _on_cancel_clicked(self) -> None:
        if self._download_worker and self._download_worker.isRunning():
            self._download_worker.cancel()
            self.cancel_btn.setEnabled(False)
            self.status_label.setText("正在取消批量保存...")

    def _on_batch_progress(self, progress: ImageBatchProgress) -> None:
        self.progress_bar.setValue(progress.completed)
        self.status_label.setText(f"正在保存图片... {progress.completed} / {progress.total}")
        stats = f"成功 {progress.succeeded} · 失败 {progress.failed} · {progress.current_file}"
        self.stats_label.setText(stats)
        task = self._manager.get_task(self._active_task_id or "")
        if task is not None:
            task.percent = (progress.completed / max(progress.total, 1)) * 100.0
            task.stats_text = stats
            self._manager.notify_external_task_updated(task.task_id)

    def _on_batch_finished(self, succeeded: int, failed: int, folder: str) -> None:
        self._set_busy(scanning=False, saving=False)
        self.status_label.setText(f"图片保存完成（成功 {succeeded} 张，失败 {failed} 张）")
        self.stats_label.setText("")
        task = self._manager.get_task(self._active_task_id or "")
        self._active_task_id = None
        if task is not None:
            task.status = "done" if succeeded > 0 else "failed"
            task.percent = 100.0
            task.filepath = folder
            task.timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if succeeded == 0 and failed > 0:
                task.error_message = f"共 {failed} 张图片下载失败，请检查代理或目标防盗链设置。"
            self._manager.notify_external_task_updated(task.task_id)

        if succeeded > 0:
            title = self._scan_result.page_title if self._scan_result else "图片批量保存"
            url = self._scan_result.page_url if self._scan_result else ""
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

    def _on_batch_cancelled(self, succeeded: int, _failed: int, folder: str) -> None:
        self._set_busy(scanning=False, saving=False)
        self.status_label.setText(f"批量保存已取消（已保存 {succeeded} 张）")
        self.stats_label.setText("")
        task = self._manager.get_task(self._active_task_id or "")
        self._active_task_id = None
        if task is not None:
            task.status = "cancelled"
            task.filepath = folder if succeeded > 0 else ""
            task.stats_text = f"已由用户取消（已保存 {succeeded} 张）"
            task.timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._manager.notify_external_task_updated(task.task_id)

    def _on_batch_failed(self, error_msg: str) -> None:
        self._set_busy(scanning=False, saving=False)
        self.status_label.setText("图片保存失败")
        task = self._manager.get_task(self._active_task_id or "")
        self._active_task_id = None
        if task is not None:
            task.status = "failed"
            task.error_message = error_msg
            self._manager.notify_external_task_updated(task.task_id)
        QMessageBox.critical(self, "保存失败", f"批量保存图片时出错：\n{error_msg}")
