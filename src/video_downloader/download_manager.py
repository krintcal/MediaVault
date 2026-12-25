"""Standalone concurrent download queue controller (1-3 parallel tasks + auto-retry)."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from video_downloader.downloader import is_retryable_download_error
from video_downloader.history import HistoryEntry, append_history, clear_history, load_history
from video_downloader.models import DownloadProgress, DownloadRequest, DownloadTask, format_bytes, format_duration
from video_downloader.workers import DownloadWorker


class DownloadManager(QObject):
    """Manages queued, active, completed, and failed download tasks independently of UI widgets."""

    tasks_rebuilt = Signal()
    task_updated = Signal(str)  # task_id
    active_count_changed = Signal(int)
    single_completed = Signal(str, str)  # (task_id, filepath)
    single_failed = Signal(str, str)  # (task_id, error_msg)
    batch_completed = Signal(int, list)  # (done_count, failed_tasks)
    log_emitted = Signal(str)

    def __init__(
        self,
        max_concurrent_downloads: int = 2,
        auto_retry_once: bool = True,
        worker_factory: Callable[[DownloadRequest], Any] | None = None,
        retry_delay_ms: int = 1500,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._max_concurrent = max(1, min(int(max_concurrent_downloads), 3))
        self._auto_retry_once = bool(auto_retry_once)
        self._worker_factory = worker_factory or DownloadWorker
        self._retry_delay_ms = max(0, int(retry_delay_ms))

        self._tasks: list[DownloadTask] = []
        self._task_by_id: dict[str, DownloadTask] = {}
        self._active_workers: dict[str, Any] = {}  # task_id -> DownloadWorker
        self._tracked_threads: set[QThread] = set()
        self._batch_session_ids: set[str] = set()
        self._external_cancel_handlers: dict[str, Callable[[], None]] = {}

    @property
    def tasks(self) -> list[DownloadTask]:
        return list(self._tasks)

    @property
    def max_concurrent_downloads(self) -> int:
        return self._max_concurrent

    @property
    def active_count(self) -> int:
        return sum(1 for t in self._tasks if t.status in {"downloading", "queued"})

    def get_task(self, task_id: str) -> DownloadTask | None:
        return self._task_by_id.get(task_id)

    def set_max_concurrent_downloads(self, value: int) -> None:
        self._max_concurrent = max(1, min(int(value), 3))
        self._pump_queue()

    def set_auto_retry_once(self, enabled: bool) -> None:
        self._auto_retry_once = bool(enabled)

    def load_initial_history(self) -> None:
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
        self.active_count_changed.emit(self.active_count)
        self.tasks_rebuilt.emit()

    def register_external_task(
        self,
        task: DownloadTask,
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        """Track a non-video task (such as an image batch save) in the unified Download List."""
        self._tasks.insert(0, task)
        self._task_by_id[task.task_id] = task
        if on_cancel is not None:
            self._external_cancel_handlers[task.task_id] = on_cancel
        self.active_count_changed.emit(self.active_count)
        self.tasks_rebuilt.emit()

    def notify_external_task_updated(self, task_id: str) -> None:
        task = self._task_by_id.get(task_id)
        if task is None:
            return
        if task.status not in {"downloading", "queued"}:
            self._external_cancel_handlers.pop(task_id, None)
        self.active_count_changed.emit(self.active_count)
        self.task_updated.emit(task_id)

    def enqueue_single(
        self,
        title: str,
        url: str,
        media_type: str,
        request: DownloadRequest,
    ) -> DownloadTask:
        task = DownloadTask(
            task_id=f"vid_{uuid.uuid4().hex[:8]}",
            title=title,
            url=url,
            media_type=media_type,
            status="queued",
            stats_text="排队等待中...",
            request=request,
        )
        self._tasks.insert(0, task)
        self._task_by_id[task.task_id] = task
        self.active_count_changed.emit(self.active_count)
        self.tasks_rebuilt.emit()
        self._pump_queue()
        return task

    def enqueue_batch(self, items: list[tuple[str, str, str, DownloadRequest]]) -> list[DownloadTask]:
        """Enqueue a batch of (title, url, media_type, request) items and track session completion."""
        new_tasks: list[DownloadTask] = []
        for title, url, media_type, req in items:
            task = DownloadTask(
                task_id=f"vid_{uuid.uuid4().hex[:8]}",
                title=title,
                url=url,
                media_type=media_type,
                status="queued",
                stats_text="排队等待中...",
                request=req,
            )
            new_tasks.append(task)
            self._batch_session_ids.add(task.task_id)

        for task in reversed(new_tasks):
            self._tasks.insert(0, task)
            self._task_by_id[task.task_id] = task

        self.log_emitted.emit(f"已添加 {len(new_tasks)} 条链接到下载列表（并发上限 {self._max_concurrent}）。")
        self.active_count_changed.emit(self.active_count)
        self.tasks_rebuilt.emit()
        self._pump_queue()
        return new_tasks

    def cancel_task(self, task_id: str) -> None:
        if task_id in self._external_cancel_handlers:
            self._external_cancel_handlers[task_id]()
            return
        worker = self._active_workers.get(task_id)
        if worker is not None:
            worker.cancel()
            task = self._task_by_id.get(task_id)
            if task is not None:
                task.stats_text = "正在取消..."
                self.task_updated.emit(task_id)
            return
        # If it is still queued, cancel it immediately.
        task = self._task_by_id.get(task_id)
        if task is not None and task.status == "queued":
            task.status = "cancelled"
            task.stats_text = "已由用户取消"
            self.active_count_changed.emit(self.active_count)
            self.task_updated.emit(task_id)
            self._check_batch_completion()

    def retry_task(self, task_id: str) -> None:
        task = self._task_by_id.get(task_id)
        if task is None or task.request is None or task.status == "downloading":
            return
        task.status = "queued"
        task.percent = 0.0
        task.error_message = ""
        task.retry_count = 0
        task.stats_text = "等待重试..."
        self.active_count_changed.emit(self.active_count)
        self.task_updated.emit(task_id)
        self._pump_queue()

    def retry_all_failed(self) -> int:
        count = 0
        for task in self._tasks:
            if task.status == "failed" and task.request is not None:
                task.status = "queued"
                task.percent = 0.0
                task.error_message = ""
                task.retry_count = 0
                task.stats_text = "等待重试..."
                count += 1
        if count > 0:
            self.active_count_changed.emit(self.active_count)
            self.tasks_rebuilt.emit()
            self._pump_queue()
        return count

    def remove_task(self, task_id: str) -> bool:
        task = self._task_by_id.get(task_id)
        if task is None or task.status == "downloading":
            return False
        self._tasks = [t for t in self._tasks if t.task_id != task_id]
        self._task_by_id.pop(task_id, None)
        self._batch_session_ids.discard(task_id)
        self.active_count_changed.emit(self.active_count)
        self.tasks_rebuilt.emit()
        return True

    def clear_completed(self) -> None:
        self._tasks = [t for t in self._tasks if t.status in {"downloading", "queued"}]
        self._task_by_id = {t.task_id: t for t in self._tasks}
        clear_history()
        self.active_count_changed.emit(self.active_count)
        self.tasks_rebuilt.emit()

    def shutdown(self) -> None:
        """Cancel all active workers and wait briefly for clean thread exit."""
        for worker in list(self._active_workers.values()):
            try:
                worker.cancel()
            except Exception:
                pass
        for handler in list(self._external_cancel_handlers.values()):
            try:
                handler()
            except Exception:
                pass
        for thread in list(self._tracked_threads):
            if thread.isRunning():
                thread.wait(2000)

    def _pump_queue(self) -> None:
        """Launch queued video/audio tasks up to `max_concurrent_downloads`."""
        while len(self._active_workers) < self._max_concurrent:
            next_task = next(
                (t for t in self._tasks if t.status == "queued" and t.request is not None),
                None,
            )
            if next_task is None:
                break
            self._start_task(next_task)

    def _start_task(self, task: DownloadTask) -> None:
        assert task.request is not None
        task.status = "downloading"
        task.percent = 0.0
        task.stats_text = "正在自动重试 (1/1)..." if task.retry_count > 0 else "正在启动下载..."
        worker = self._worker_factory(task.request)
        self._active_workers[task.task_id] = worker

        if isinstance(worker, QThread):
            self._tracked_threads.add(worker)
            worker.finished.connect(lambda w=worker: self._release_thread(w))

        tid = task.task_id
        worker.progress.connect(lambda prog, t_id=tid: self._on_worker_progress(t_id, prog))
        worker.finished_ok.connect(lambda fp, t_id=tid: self._on_worker_finished(t_id, fp))
        worker.cancelled.connect(lambda t_id=tid: self._on_worker_cancelled(t_id))
        worker.failed.connect(lambda err, t_id=tid: self._on_worker_failed(t_id, err))

        self.log_emitted.emit(f"开始下载：{task.url}")
        self.active_count_changed.emit(self.active_count)
        self.task_updated.emit(tid)
        worker.start()

    def _release_thread(self, thread: QThread) -> None:
        self._tracked_threads.discard(thread)
        thread.deleteLater()

    def _on_worker_progress(self, task_id: str, progress: DownloadProgress) -> None:
        task = self._task_by_id.get(task_id)
        if task is None:
            return
        if progress.status == "downloading":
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
            task.percent = progress.percent
            task.stats_text = stats_str or progress.message or "正在下载..."
            self.task_updated.emit(task_id)
        elif progress.status == "postprocessing":
            task.percent = 100.0
            task.stats_text = progress.message or "正在合并/转码..."
            self.task_updated.emit(task_id)

    def _on_worker_finished(self, task_id: str, filepath: str) -> None:
        self._active_workers.pop(task_id, None)
        task = self._task_by_id.get(task_id)
        in_batch = task_id in self._batch_session_ids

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
            self.log_emitted.emit(f"下载完成：{filepath or task.title}")
            self.task_updated.emit(task_id)

        self.active_count_changed.emit(self.active_count)
        self._pump_queue()

        if in_batch:
            self._check_batch_completion()
        else:
            self.single_completed.emit(task_id, filepath)

    def _on_worker_cancelled(self, task_id: str) -> None:
        self._active_workers.pop(task_id, None)
        task = self._task_by_id.get(task_id)
        if task is not None:
            task.status = "cancelled"
            task.stats_text = "已由用户取消"
            self.task_updated.emit(task_id)
        self.log_emitted.emit("下载已取消。")
        self.active_count_changed.emit(self.active_count)
        self._pump_queue()
        self._check_batch_completion()

    def _on_worker_failed(self, task_id: str, error_msg: str) -> None:
        self._active_workers.pop(task_id, None)
        task = self._task_by_id.get(task_id)
        in_batch = task_id in self._batch_session_ids

        if (
            task is not None
            and self._auto_retry_once
            and task.retry_count < 1
            and task.request is not None
            and is_retryable_download_error(error_msg)
        ):
            task.retry_count += 1
            task.status = "queued"
            task.percent = 0.0
            task.stats_text = "网络抖动，正在自动重试 (1/1)..."
            self.log_emitted.emit(f"检测到瞬态网络错误，自动重试 (1/1)：{task.url}")
            self.active_count_changed.emit(self.active_count)
            self.task_updated.emit(task_id)
            if self._retry_delay_ms > 0:
                QTimer.singleShot(self._retry_delay_ms, self._pump_queue)
            else:
                self._pump_queue()
            return

        if task is not None:
            task.status = "failed"
            task.error_message = error_msg
            task.timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self.task_updated.emit(task_id)

        self.log_emitted.emit(f"下载失败：{error_msg}")
        self.active_count_changed.emit(self.active_count)
        self._pump_queue()

        if in_batch:
            self._check_batch_completion()
        else:
            self.single_failed.emit(task_id, error_msg)

    def _check_batch_completion(self) -> None:
        if not self._batch_session_ids:
            return
        session_tasks = [self._task_by_id[tid] for tid in self._batch_session_ids if tid in self._task_by_id]
        if any(t.status in {"queued", "downloading"} for t in session_tasks):
            return
        # All batch tasks have reached a terminal state (done / failed / cancelled).
        self._batch_session_ids.clear()
        done_cnt = sum(1 for t in session_tasks if t.status == "done")
        failed_tasks = [t for t in session_tasks if t.status == "failed"]
        if done_cnt > 0 or failed_tasks:
            self.log_emitted.emit(f"批量队列完成：成功 {done_cnt} 条，失败 {len(failed_tasks)} 条。")
            self.batch_completed.emit(done_cnt, failed_tasks)
