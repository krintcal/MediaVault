"""Page 3: Unified live Download List driven by DownloadManager signals."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from video_downloader.download_manager import DownloadManager
from video_downloader.models import DownloadTask
from video_downloader.ui.dialogs import format_user_error, reveal_in_finder
from video_downloader.ui.styles import ThemePalette
from video_downloader.ui.widgets import DownloadTaskCard, EmptyStateWidget


class DownloadsPage(QWidget):
    """Live download queue view with status filter chips, retry, cancel, and error details."""

    def __init__(self, manager: DownloadManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._manager = manager
        self._filter_key = "all"
        self._task_cards: dict[str, DownloadTaskCard] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        top_bar = QWidget()
        top_row = QHBoxLayout(top_bar)
        top_row.setContentsMargins(2, 2, 2, 2)
        top_row.setSpacing(8)

        self._filter_group = QButtonGroup(self)
        self._filter_group.setExclusive(True)
        self._filter_buttons: dict[str, QPushButton] = {}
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
            chip.clicked.connect(lambda _c=False, k=key: self.set_filter(k))
            self._filter_group.addButton(chip)
            self._filter_buttons[key] = chip
            top_row.addWidget(chip)

        top_row.addStretch()

        self.retry_failed_btn = QPushButton("重试全部失败")
        self.retry_failed_btn.setFixedHeight(30)
        self.retry_failed_btn.clicked.connect(self._manager.retry_all_failed)

        self.clear_done_btn = QPushButton("清空已完成")
        self.clear_done_btn.setObjectName("dangerButton")
        self.clear_done_btn.setFixedHeight(30)
        self.clear_done_btn.clicked.connect(self._manager.clear_completed)

        top_row.addWidget(self.retry_failed_btn)
        top_row.addWidget(self.clear_done_btn)
        layout.addWidget(top_bar)

        self._stack = QStackedWidget()
        empty_card = QFrame()
        empty_card.setObjectName("card")
        ec_layout = QVBoxLayout(empty_card)
        self.empty_state = EmptyStateWidget(
            "empty_history",
            "下载列表为空",
            "开始视频、音频或图片下载后，这里会实时展示并发进度、队列状态与失败原因",
        )
        ec_layout.addWidget(self.empty_state)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; }")

        container = QWidget()
        container.setObjectName("scrollContent")
        container.setStyleSheet("QWidget#scrollContent { background: transparent; }")
        self._list_layout = QVBoxLayout(container)
        self._list_layout.setContentsMargins(0, 0, 4, 0)
        self._list_layout.setSpacing(10)
        self._list_layout.addStretch()
        self._scroll.setWidget(container)

        self._stack.addWidget(empty_card)
        self._stack.addWidget(self._scroll)
        layout.addWidget(self._stack, stretch=1)

        self._manager.tasks_rebuilt.connect(self.rebuild)
        self._manager.task_updated.connect(self._refresh_single_card)

    def apply_theme(self, theme: ThemePalette) -> None:
        self.empty_state.apply_theme(theme)

    def set_filter(self, filter_key: str) -> None:
        self._filter_key = filter_key
        btn = self._filter_buttons.get(filter_key)
        if btn is not None:
            btn.setChecked(True)
        self.rebuild()

    def _matches_filter(self, task: DownloadTask) -> bool:
        if self._filter_key == "active":
            return task.status in {"downloading", "queued"}
        if self._filter_key == "done":
            return task.status == "done"
        if self._filter_key == "failed":
            return task.status in {"failed", "cancelled"}
        return True

    def _create_card(self, task: DownloadTask) -> DownloadTaskCard:
        card = DownloadTaskCard(task)
        card.cancel_requested.connect(self._manager.cancel_task)
        card.retry_requested.connect(self._manager.retry_task)
        card.reveal_requested.connect(self._on_reveal_requested)
        card.remove_requested.connect(self._manager.remove_task)
        card.details_requested.connect(self._on_details_requested)
        return card

    def rebuild(self) -> None:
        self._task_cards.clear()
        while self._list_layout.count() > 1:
            item = self._list_layout.takeAt(0)
            w = item.widget() if item else None
            if w is not None:
                w.deleteLater()

        tasks = self._manager.tasks
        visible = [t for t in tasks if self._matches_filter(t)]
        for task in visible:
            card = self._create_card(task)
            self._task_cards[task.task_id] = card
            self._list_layout.insertWidget(self._list_layout.count() - 1, card)

        self._stack.setCurrentIndex(1 if visible else 0)
        self._sync_retry_all_btn(tasks)

    def _refresh_single_card(self, task_id: str) -> None:
        task = self._manager.get_task(task_id)
        if task is None:
            return
        card = self._task_cards.get(task_id)
        if card is not None:
            if not self._matches_filter(task):
                self.rebuild()
                return
            card.update_task(task)
        elif self._matches_filter(task):
            self.rebuild()
            return
        self._sync_retry_all_btn(self._manager.tasks)

    def _sync_retry_all_btn(self, tasks: list[DownloadTask]) -> None:
        has_failed = any(t.status == "failed" and t.request is not None for t in tasks)
        self.retry_failed_btn.setEnabled(has_failed)

    def _on_reveal_requested(self, task_id: str) -> None:
        task = self._manager.get_task(task_id)
        if task and task.filepath:
            reveal_in_finder(task.filepath)

    def _on_details_requested(self, task_id: str) -> None:
        task = self._manager.get_task(task_id)
        if not task:
            return
        msg = (
            f"任务：{task.title}\n"
            f"链接：{task.url}\n\n"
            f"失败原因：\n{format_user_error(task.error_message or '未知错误')}"
        )
        QMessageBox.warning(self, "下载失败详情", msg)
