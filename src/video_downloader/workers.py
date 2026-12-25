"""QThread workers to keep video parsing, image scanning, thumbnails, and downloads off the UI thread."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

from video_downloader.downloader import (
    DownloadCancelledError,
    download_video,
    parse_playlist,
    parse_video,
    strip_ansi,
)
from video_downloader.image_sniffer import download_images_batch, fetch_image_bytes, sniff_webpage_images
from video_downloader.models import (
    AuthConfig,
    DownloadProgress,
    DownloadRequest,
    ImageBatchProgress,
    ImageItem,
    ImageScanResult,
    NetworkConfig,
    PlaylistInfo,
    VideoInfo,
)


class ParseWorker(QThread):
    """Parses video metadata and available formats in a background thread."""

    status_changed = Signal(str)
    parsed = Signal(object)  # VideoInfo
    failed = Signal(str)

    def __init__(
        self,
        url: str,
        auth: AuthConfig | None = None,
        network: NetworkConfig | None = None,
    ) -> None:
        super().__init__()
        self._url = url
        self._auth = auth
        self._network = network

    def run(self) -> None:
        try:
            info: VideoInfo = parse_video(
                self._url,
                auth=self._auth,
                network=self._network,
                on_status=self.status_changed.emit,
            )
            self.parsed.emit(info)
        except Exception as exc:
            self.failed.emit(strip_ansi(str(exc)))


class PlaylistParseWorker(QThread):
    """Fast flat-extracts a playlist, multi-P collection, or channel in a background thread."""

    status_changed = Signal(str)
    parsed = Signal(object)  # PlaylistInfo
    failed = Signal(str)

    def __init__(
        self,
        url: str,
        auth: AuthConfig | None = None,
        network: NetworkConfig | None = None,
        max_items: int = 100,
    ) -> None:
        super().__init__()
        self._url = url
        self._auth = auth
        self._network = network
        self._max_items = max_items

    def run(self) -> None:
        try:
            pl: PlaylistInfo = parse_playlist(
                self._url,
                auth=self._auth,
                network=self._network,
                max_items=self._max_items,
                on_status=self.status_changed.emit,
            )
            self.parsed.emit(pl)
        except Exception as exc:
            self.failed.emit(strip_ansi(str(exc)))


class ThumbnailWorker(QThread):
    """Fetches a single video thumbnail or preview image in a background thread (proxy-aware)."""

    loaded = Signal(bytes)
    failed = Signal()

    def __init__(self, image_url: str, referer: str = "", proxy: str = "", timeout: int = 10) -> None:
        super().__init__()
        self._image_url = image_url
        self._referer = referer
        self._proxy = proxy
        self._timeout = timeout

    def run(self) -> None:
        try:
            data, _ = fetch_image_bytes(
                self._image_url,
                referer=self._referer,
                proxy=self._proxy,
                timeout=self._timeout,
            )
            if data:
                self.loaded.emit(data)
            else:
                self.failed.emit()
        except Exception:
            self.failed.emit()


class DownloadWorker(QThread):
    """Downloads and merges the selected video/audio stream in a background thread."""

    progress = Signal(object)  # DownloadProgress
    finished_ok = Signal(str)  # final file path (or empty string)
    cancelled = Signal()
    failed = Signal(str)

    def __init__(self, request: DownloadRequest) -> None:
        super().__init__()
        self._request = request
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        try:
            final_path = download_video(
                self._request,
                on_progress=self.progress.emit,
                is_cancelled=self._cancel_event.is_set,
            )
            self.finished_ok.emit(str(final_path) if final_path else "")
        except DownloadCancelledError:
            self.cancelled.emit()
        except Exception as exc:
            self.failed.emit(strip_ansi(str(exc)))


class ImageScanWorker(QThread):
    """Scans a webpage for downloadable images in a background thread."""

    status_changed = Signal(str)
    scanned = Signal(object)  # ImageScanResult
    failed = Signal(str)

    def __init__(self, url: str, network: NetworkConfig | None = None) -> None:
        super().__init__()
        self._url = url
        self._network = network

    def run(self) -> None:
        try:
            result: ImageScanResult = sniff_webpage_images(
                self._url,
                network=self._network,
                on_status=self.status_changed.emit,
            )
            self.scanned.emit(result)
        except Exception as exc:
            self.failed.emit(strip_ansi(str(exc)))


class ImageThumbLoader(QObject):
    """Viewport-driven on-demand thumbnail loader with generation isolation and fast cancellation."""

    thumb_ready = Signal(int, str, bytes)  # (generation, image_url, raw_bytes)

    def __init__(self, max_workers: int = 4, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._max_workers = max_workers
        self._pool: ThreadPoolExecutor | None = None
        self._lock = threading.Lock()
        self._generation = 0
        self._in_flight: set[str] = set()
        self._closed = False

    @property
    def generation(self) -> int:
        return self._generation

    def _ensure_pool(self) -> ThreadPoolExecutor:
        if self._pool is None:
            self._pool = ThreadPoolExecutor(max_workers=self._max_workers, thread_name_prefix="mv_thumb")
        return self._pool

    def reset(self) -> int:
        """Advance generation and discard pending/in-flight tracking for a fresh scan."""
        with self._lock:
            self._generation += 1
            self._in_flight.clear()
            old_pool = self._pool
            self._pool = None
        if old_pool is not None:
            old_pool.shutdown(wait=False, cancel_futures=True)
        return self._generation

    def request_items(self, items: list[ImageItem], proxy: str = "") -> None:
        """Submit only unrequested visible items to the bounded worker pool."""
        if self._closed or not items:
            return
        with self._lock:
            gen = self._generation
            to_submit: list[ImageItem] = []
            for item in items:
                if item.url not in self._in_flight:
                    self._in_flight.add(item.url)
                    to_submit.append(item)
            if not to_submit:
                return
            pool = self._ensure_pool()

        def _fetch(target: ImageItem, expected_gen: int) -> None:
            if self._closed or self._generation != expected_gen:
                return
            try:
                data, _ = fetch_image_bytes(target.url, referer=target.referer, proxy=proxy, timeout=8)
                if data and not self._closed and self._generation == expected_gen:
                    self.thumb_ready.emit(expected_gen, target.url, data)
            except Exception:
                return
            finally:
                with self._lock:
                    if self._generation == expected_gen:
                        self._in_flight.discard(target.url)

        for item in to_submit:
            try:
                pool.submit(_fetch, item, gen)
            except RuntimeError:
                break

    def shutdown(self) -> None:
        self._closed = True
        self.reset()


class ImageDownloadWorker(QThread):
    """Concurrently downloads selected images to disk with dedicated cancellation signal."""

    progress = Signal(object)  # ImageBatchProgress
    finished_ok = Signal(int, int, str)  # (succeeded, failed, folder_path)
    cancelled = Signal(int, int, str)  # (succeeded, failed, folder_path)
    failed = Signal(str)

    def __init__(
        self,
        items: list[ImageItem],
        output_dir: Path,
        subfolder_name: str,
        network: NetworkConfig | None = None,
    ) -> None:
        super().__init__()
        self._items = items
        self._output_dir = output_dir
        self._subfolder_name = subfolder_name
        self._network = network
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        try:
            ok, err, folder = download_images_batch(
                self._items,
                output_dir=self._output_dir,
                subfolder_name=self._subfolder_name,
                network=self._network,
                on_progress=self.progress.emit,
                is_cancelled=self._cancel_event.is_set,
            )
            if self._cancel_event.is_set():
                self.cancelled.emit(ok, err, str(folder))
            else:
                self.finished_ok.emit(ok, err, str(folder))
        except Exception as exc:
            self.failed.emit(strip_ansi(str(exc)))


class UpdateCheckWorker(QThread):
    """Checks GitHub Releases for a newer MediaVault version in the background."""

    checked = Signal(object)  # UpdateCheckResult
    failed = Signal(str)

    def __init__(self, proxy: str = "") -> None:
        super().__init__()
        self._proxy = proxy

    def run(self) -> None:
        try:
            from video_downloader.updater import check_for_updates

            result = check_for_updates(proxy=self._proxy)
            self.checked.emit(result)
        except Exception as exc:
            self.failed.emit(strip_ansi(str(exc)))
