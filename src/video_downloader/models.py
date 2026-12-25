"""Data models for video metadata, format choices, image discovery, and download progress."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


def format_bytes(num_bytes: int | float | None) -> str:
    """Format a byte count into a human-readable string."""
    if num_bytes is None or num_bytes < 0:
        return "未知大小"
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return "未知大小"


def format_duration(seconds: int | float | None) -> str:
    """Format duration in seconds to HH:MM:SS or MM:SS."""
    if seconds is None or seconds < 0:
        return "未知时长"
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


@dataclass(slots=True)
class VideoFormat:
    """Represents a selectable video stream parsed from a web page."""

    format_id: str
    ext: str
    resolution: str
    height: int | None
    fps: float | None
    vcodec: str
    acodec: str
    filesize: int | None
    tbr: float | None
    has_video: bool
    has_audio: bool
    note: str = ""
    direct_url: str | None = None
    referer: str | None = None

    @property
    def human_filesize(self) -> str:
        return format_bytes(self.filesize)

    def display_label(self) -> str:
        """Build a concise user-facing label for the quality dropdown."""
        res_part = f"{self.height}p" if self.height else (self.resolution or "未知画质")
        if self.fps and self.fps >= 45:
            res_part = f"{res_part} {int(round(self.fps))}fps"

        parts = [res_part, self.ext.upper()]
        if self.filesize:
            parts.append(self.human_filesize)
        elif self.tbr:
            parts.append(f"{int(round(self.tbr))} kbps")

        stream_tag = "音视频" if (self.has_video and self.has_audio) else "视频+自动合流音频"
        parts.append(stream_tag)
        if self.note:
            parts.append(self.note)
        return " · ".join(parts)


@dataclass(slots=True)
class VideoInfo:
    """Parsed metadata for a web video URL."""

    url: str
    title: str
    uploader: str
    duration: int | None
    thumbnail_url: str | None
    extractor: str
    formats: list[VideoFormat] = field(default_factory=list)

    @property
    def human_duration(self) -> str:
        return format_duration(self.duration)


@dataclass(slots=True)
class AuthConfig:
    """Optional browser or cookie-file authentication for yt-dlp."""

    mode: str = "none"  # "none", "browser", or "file"
    browser: str = ""  # e.g. "chrome", "safari", "edge", "firefox", "brave"
    cookie_file: Path | None = None


@dataclass(slots=True)
class NetworkConfig:
    """Network and transport tuning options for maximum compatibility."""

    proxy: str = ""
    concurrent_fragments: int = 6
    enable_dynamic_sniffer: bool = True


@dataclass(slots=True)
class DownloadRequest:
    """Parameters describing a single video download job."""

    url: str
    output_dir: Path
    format_selector: str
    merge_output_format: str = "mp4"
    auth: AuthConfig = field(default_factory=AuthConfig)
    network: NetworkConfig = field(default_factory=NetworkConfig)
    direct_url: str | None = None
    referer: str | None = None


@dataclass(slots=True)
class DownloadProgress:
    """Progress snapshot emitted while downloading or merging a video."""

    status: str
    percent: float = 0.0
    downloaded_bytes: int = 0
    total_bytes: int | None = None
    speed: float | None = None
    eta: int | None = None
    filename: str | None = None
    message: str = ""


@dataclass(slots=True)
class ImageItem:
    """Represents a discoverable image asset on a web page."""

    url: str
    filename: str
    ext: str
    width: int | None = None
    height: int | None = None
    alt: str = ""
    referer: str = ""

    @property
    def is_likely_icon(self) -> bool:
        if self.width is not None and self.height is not None:
            if self.width < 120 and self.height < 120:
                return True
        lower = (self.url + " " + self.filename).lower()
        return any(tok in lower for tok in ("favicon", "sprite", "emoji", "icon-", "/icons/"))


@dataclass(slots=True)
class ImageScanResult:
    """Collection of images discovered on a webpage."""

    page_url: str
    page_title: str
    images: list[ImageItem] = field(default_factory=list)
    source: str = "HTML"


@dataclass(slots=True)
class ImageBatchProgress:
    """Progress snapshot emitted during concurrent image batch download."""

    completed: int
    total: int
    succeeded: int
    failed: int
    current_file: str = ""


@dataclass(slots=True)
class DownloadTask:
    """Unified live download item tracked in the Download List."""

    task_id: str
    title: str
    url: str
    media_type: str  # "video", "audio", "images"
    status: str = "queued"  # "queued", "downloading", "done", "failed", "cancelled"
    percent: float = 0.0
    stats_text: str = ""
    filepath: str = ""
    error_message: str = ""
    timestamp: str = ""
    retry_count: int = 0
    request: DownloadRequest | None = None
