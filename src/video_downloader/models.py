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


def parse_timestamp_seconds(text: str) -> float | None:
    """Parse SS, MM:SS, or HH:MM:SS (with optional decimal seconds) into seconds."""
    raw = text.strip().replace("：", ":")
    if not raw:
        return None
    parts = raw.split(":")
    if len(parts) > 3:
        raise ValueError(f"时间格式无效：「{text}」（请使用如 01:20 或 1:02:30）")
    try:
        nums = [float(p) for p in parts]
    except ValueError as exc:
        raise ValueError(f"时间格式无效：「{text}」（请使用数字和冒号，如 01:20）") from exc
    if any(n < 0 for n in nums):
        raise ValueError("时间不能为负数。")
    if len(nums) == 1:
        return nums[0]
    if len(nums) == 2:
        if nums[1] >= 60:
            raise ValueError(f"秒数应小于 60：「{text}」")
        return nums[0] * 60.0 + nums[1]
    if nums[1] >= 60 or nums[2] >= 60:
        raise ValueError(f"分钟和秒数应小于 60：「{text}」")
    return nums[0] * 3600.0 + nums[1] * 60.0 + nums[2]


def validate_clip_range(
    start_text: str,
    end_text: str,
    max_duration: int | None = None,
) -> tuple[float | None, float | None]:
    """Validate optional clip start/end timestamps and return (start_sec, end_sec)."""
    start_sec = parse_timestamp_seconds(start_text)
    end_sec = parse_timestamp_seconds(end_text)
    if start_sec is None and end_sec is None:
        return None, None
    effective_start = start_sec if start_sec is not None else 0.0
    if end_sec is not None and end_sec <= effective_start:
        raise ValueError("裁剪结束时间必须大于开始时间。")
    if max_duration is not None and max_duration > 0:
        if effective_start >= max_duration:
            raise ValueError(f"裁剪开始时间已超出视频总时长（{format_duration(max_duration)}）。")
    return start_sec, end_sec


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
class SubtitleTrack:
    """Represents an available manual or auto-generated subtitle language track."""

    lang: str
    name: str
    is_auto: bool = False

    def display_label(self) -> str:
        tag = "自动字幕" if self.is_auto else "人工字幕"
        return f"{self.name} ({self.lang} · {tag})"


@dataclass(slots=True)
class PlaylistEntry:
    """A single selectable item inside a playlist, multi-part video, or channel."""

    index: int
    title: str
    url: str
    duration: int | None = None
    uploader: str = ""

    @property
    def human_duration(self) -> str:
        return format_duration(self.duration) if self.duration is not None else ""


@dataclass(slots=True)
class PlaylistInfo:
    """Flat metadata for a playlist, multi-P collection, or channel."""

    url: str
    title: str
    uploader: str
    extractor: str
    entries: list[PlaylistEntry] = field(default_factory=list)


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
    subtitles: list[SubtitleTrack] = field(default_factory=list)
    has_playlist: bool = False
    playlist_info: PlaylistInfo | None = None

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
    subtitle_mode: str = "none"  # "none", "external_srt", "external_vtt", "embed"
    subtitle_langs: list[str] = field(default_factory=list)
    download_thumbnail: bool = False
    thumbnail_url: str | None = None
    clip_start: float | None = None
    clip_end: float | None = None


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
