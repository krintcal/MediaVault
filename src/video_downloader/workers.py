"""QThread workers to keep video parsing, image scanning, thumbnails, and downloads off the UI thread."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from video_downloader.downloader import DownloadCancelledError, download_video, parse_video, strip_ansi
from video_downloader.image_sniffer import download_images_batch, fetch_image_bytes, sniff_webpage_images
from video_downloader.models import (
    AuthConfig,
    DownloadProgress,
    DownloadRequest,
    ImageBatchProgress,
    ImageItem,
    ImageScanResult,
    NetworkConfig,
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


class ImageThumbBatchWorker(QThread):
    """Concurrently loads thumbnail previews for discovered gallery images with fast cancellation."""

    thumb_ready = Signal(int, str, bytes)  # (generation, image_url, raw_bytes)

    def __init__(self, items: list[ImageItem], proxy: str = "", generation: int = 0) -> None:
        super().__init__()
        self._items = items[:60]  # cap preview prefetch for snappy UI
        self._proxy = proxy
        self._generation = generation
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        def _load_one(item: ImageItem) -> None:
            if self._stop_event.is_set():
                return
            try:
                data, _ = fetch_image_bytes(item.url, referer=item.referer, proxy=self._proxy, timeout=8)
                if data and not self._stop_event.is_set():
                    self.thumb_ready.emit(self._generation, item.url, data)
            except Exception:
                return

        pool = ThreadPoolExecutor(max_workers=6)
        try:
            futures = [pool.submit(_load_one, item) for item in self._items]
            for fut in futures:
                if self._stop_event.is_set():
                    break
                try:
                    fut.result(timeout=9)
                except Exception:
                    pass
        finally:
            # Do not block waiting for in-flight HTTP requests when cancelled.
            pool.shutdown(wait=False, cancel_futures=True)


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
