"""QThread workers to keep video parsing, image scanning, thumbnails, and downloads off the UI thread."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request, urlopen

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
    """Fetches a single video thumbnail image in a background thread."""

    loaded = Signal(bytes)

    def __init__(self, thumbnail_url: str) -> None:
        super().__init__()
        self._thumbnail_url = thumbnail_url

    def run(self) -> None:
        try:
            req = Request(
                self._thumbnail_url,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            with urlopen(req, timeout=8) as resp:
                data = resp.read()
            if data:
                self.loaded.emit(data)
        except Exception:
            return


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
    """Concurrently loads thumbnail previews for discovered gallery images."""

    thumb_ready = Signal(str, bytes)  # (image_url, raw_bytes)

    def __init__(self, items: list[ImageItem], proxy: str = "") -> None:
        super().__init__()
        self._items = items[:60]  # cap preview prefetch for snappy UI
        self._proxy = proxy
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
                    self.thumb_ready.emit(item.url, data)
            except Exception:
                return

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(_load_one, item) for item in self._items]
            for fut in futures:
                if self._stop_event.is_set():
                    break
                try:
                    fut.result()
                except Exception:
                    pass


class ImageDownloadWorker(QThread):
    """Concurrently downloads selected images to disk."""

    progress = Signal(object)  # ImageBatchProgress
    finished_ok = Signal(int, int, str)  # (succeeded, failed, folder_path)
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
            self.finished_ok.emit(ok, err, str(folder))
        except Exception as exc:
            self.failed.emit(strip_ansi(str(exc)))
