"""Core yt-dlp and ffmpeg integration for parsing and downloading web videos."""

from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse
from urllib.request import Request

from video_downloader.models import (
    AuthConfig,
    DownloadProgress,
    DownloadRequest,
    NetworkConfig,
    VideoFormat,
    VideoInfo,
)
from video_downloader.sniffer import _urllib_urlopen, extract_media_from_html, sniff_webpage_media

_IGNORED_EXTENSIONS = {"mhtml", "jpg", "jpeg", "png", "webp", "vtt", "srt", "ass"}
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
_TLS_FALLBACK_TRIGGERS = (
    "unexpected_eof_while_reading",
    "eof occurred in violation of protocol",
    "sslerror",
    "ssl:",
    "http error 403",
    "connection reset",
    "remotedisconnected",
    "tls",
)
_RETRYABLE_ERROR_MARKERS = (
    "timed out",
    "timeout",
    "http error 429",
    "429 too many requests",
    "http error 502",
    "http error 503",
    "http error 504",
    "connection reset",
    "connection aborted",
    "remotedisconnected",
    "unexpected_eof_while_reading",
    "incomplete read",
    "temporarily unavailable",
)
_NON_RETRYABLE_ERROR_MARKERS = (
    "http error 404",
    "http error 410",
    "unsupported url",
    "人机验证",
    "访问限制",
    "sign in to confirm",
    "not found",
)


def is_retryable_download_error(error_msg: str) -> bool:
    """Return True only for transient network/rate-limit errors worth one automatic retry."""
    lower = (error_msg or "").lower()
    if any(bad in lower for bad in _NON_RETRYABLE_ERROR_MARKERS):
        return False
    return any(marker in lower for marker in _RETRYABLE_ERROR_MARKERS)
_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class DownloadCancelledError(Exception):
    """Raised when the user cancels an in-progress download."""


def strip_ansi(text: str) -> str:
    """Remove terminal ANSI color escape codes from yt-dlp messages."""
    return _ANSI_ESCAPE_RE.sub("", text).strip()


def has_curl_cffi() -> bool:
    """Return True when curl_cffi is installed for resilient TLS transport."""
    return importlib.util.find_spec("curl_cffi") is not None


def should_retry_with_impersonate(error_message: str) -> bool:
    """Detect TLS/EOF/HTTP transport errors that benefit from curl_cffi fallback."""
    lower = error_message.lower()
    return any(trigger in lower for trigger in _TLS_FALLBACK_TRIGGERS)


def validate_url(url: str) -> str:
    """Validate and normalize a web video URL."""
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("请输入视频网页链接。")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("链接格式无效，请输入以 http:// 或 https:// 开头的完整网址。")
    return cleaned


def resolve_ffmpeg_path() -> str | None:
    """Locate ffmpeg from PyInstaller bundle, system PATH, or imageio-ffmpeg."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled_bin = Path(meipass) / "ffmpeg"
        if bundled_bin.exists():
            return str(bundled_bin)

    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg

    try:
        import imageio_ffmpeg

        bundled = imageio_ffmpeg.get_ffmpeg_exe()
        if bundled and Path(bundled).exists():
            return bundled
    except Exception:
        return None
    return None


def apply_auth_options(ydl_opts: dict[str, Any], auth: AuthConfig | None) -> None:
    """Attach optional browser or cookiefile authentication to yt-dlp options."""
    if auth is None or auth.mode == "none":
        return
    if auth.mode == "browser" and auth.browser:
        ydl_opts["cookiesfrombrowser"] = (auth.browser,)
    elif auth.mode == "file" and auth.cookie_file:
        cookie_path = Path(auth.cookie_file).expanduser()
        if not cookie_path.exists():
            raise FileNotFoundError(f"找不到 Cookies 文件：{cookie_path}")
        ydl_opts["cookiefile"] = str(cookie_path)


def apply_network_options(
    ydl_opts: dict[str, Any],
    network: NetworkConfig | None,
    use_impersonate: bool = False,
) -> None:
    """Configure retries, proxy, concurrency, and optional curl_cffi transport."""
    cfg = network or NetworkConfig()
    ydl_opts["retries"] = 5
    ydl_opts["fragment_retries"] = 5
    ydl_opts["extractor_retries"] = 3
    ydl_opts["file_access_retries"] = 3
    ydl_opts["socket_timeout"] = 20
    ydl_opts["continuedl"] = True
    ydl_opts["http_chunk_size"] = 10 * 1024 * 1024
    ydl_opts["concurrent_fragment_downloads"] = max(1, min(cfg.concurrent_fragments, 16))
    ydl_opts["http_headers"] = {"User-Agent": _DEFAULT_USER_AGENT}

    proxy = cfg.proxy.strip()
    if proxy:
        ydl_opts["proxy"] = proxy

    if use_impersonate and has_curl_cffi():
        try:
            from yt_dlp.networking.impersonate import ImpersonateTarget

            ydl_opts["impersonate"] = ImpersonateTarget("chrome")
        except Exception:
            pass


def build_format_options(raw_formats: list[dict[str, Any]]) -> list[VideoFormat]:
    """Filter, normalize, deduplicate, and sort playable video formats."""
    deduped: dict[tuple[int | None, str, bool, int], VideoFormat] = {}

    for item in raw_formats:
        format_id = str(item.get("format_id") or "").strip()
        ext = str(item.get("ext") or "").lower().strip()
        if not format_id or not ext or ext in _IGNORED_EXTENSIONS:
            continue

        vcodec = str(item.get("vcodec") or "none")
        acodec = str(item.get("acodec") or "none")
        has_video = vcodec != "none"
        has_audio = acodec != "none"

        # Some generic direct-file extractors omit vcodec/acodec; treat known video extensions as playable.
        if not has_video and vcodec == "none" and acodec == "none" and ext in {"mp4", "webm", "mkv", "mov", "flv", "ts"}:
            has_video = True
            has_audio = True

        if not has_video:
            continue

        height_val = item.get("height")
        height = int(height_val) if isinstance(height_val, (int, float)) and height_val > 0 else None
        fps_val = item.get("fps")
        fps = float(fps_val) if isinstance(fps_val, (int, float)) and fps_val > 0 else None
        filesize = item.get("filesize") or item.get("filesize_approx")
        filesize_int = int(filesize) if isinstance(filesize, (int, float)) and filesize > 0 else None
        tbr_val = item.get("tbr")
        tbr = float(tbr_val) if isinstance(tbr_val, (int, float)) and tbr_val > 0 else None

        resolution = str(item.get("resolution") or "")
        if not resolution and height:
            width = item.get("width")
            resolution = f"{int(width)}x{height}" if isinstance(width, (int, float)) and width > 0 else f"{height}p"

        note = str(item.get("format_note") or "").strip()
        if note.lower() in {f"{height}p", "default"}:
            note = ""

        candidate = VideoFormat(
            format_id=format_id,
            ext=ext,
            resolution=resolution,
            height=height,
            fps=fps,
            vcodec=vcodec,
            acodec=acodec,
            filesize=filesize_int,
            tbr=tbr,
            has_video=has_video,
            has_audio=has_audio,
            note=note,
        )

        fps_bucket = int(round(fps)) if fps and fps >= 45 else 30
        key = (height, ext, has_audio, fps_bucket)
        existing = deduped.get(key)
        if existing is None or _format_quality_score(candidate) > _format_quality_score(existing):
            deduped[key] = candidate

    formats = list(deduped.values())
    formats.sort(key=_format_sort_key, reverse=True)
    return formats


def _format_quality_score(fmt: VideoFormat) -> tuple[float, int]:
    return (fmt.tbr or 0.0, fmt.filesize or 0)


def _format_sort_key(fmt: VideoFormat) -> tuple[int, float, int, int, float]:
    ext_priority = {"mp4": 3, "webm": 2, "mkv": 1}.get(fmt.ext, 0)
    return (
        fmt.height or 0,
        fmt.fps or 0.0,
        1 if fmt.has_audio else 0,
        ext_priority,
        fmt.tbr or 0.0,
    )


def build_format_selector(selected_format: VideoFormat | None, container: str = "mp4") -> str:
    """Construct a yt-dlp format selector string for the chosen stream and output container."""
    normalized_container = container.lower().strip()
    if normalized_container in {"mp3", "m4a"}:
        return "bestaudio/best"

    if selected_format is None:
        if normalized_container == "mp4":
            return "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"
        return "bestvideo+bestaudio/best"

    if selected_format.has_video and selected_format.has_audio:
        return f"{selected_format.format_id}/best"

    if normalized_container == "mp4":
        return (
            f"{selected_format.format_id}+bestaudio[ext=m4a]/"
            f"{selected_format.format_id}+bestaudio/"
            f"{selected_format.format_id}"
        )
    return f"{selected_format.format_id}+bestaudio/{selected_format.format_id}"


def _extract_info_once(
    url: str,
    auth: AuthConfig | None,
    network: NetworkConfig | None,
    use_impersonate: bool,
) -> dict[str, Any]:
    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "color": "never",
    }
    ffmpeg_path = resolve_ffmpeg_path()
    if ffmpeg_path:
        ydl_opts["ffmpeg_location"] = ffmpeg_path
    apply_auth_options(ydl_opts, auth)
    apply_network_options(ydl_opts, network, use_impersonate=use_impersonate)

    import yt_dlp

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if not isinstance(info, dict):
        raise RuntimeError("未能解析到有效的视频信息。")
    return info


def parse_video(
    url: str,
    auth: AuthConfig | None = None,
    network: NetworkConfig | None = None,
    on_status: Callable[[str], None] | None = None,
) -> VideoInfo:
    """Fetch video metadata and available formats without downloading media."""
    cleaned_url = validate_url(url)
    try:
        info = _extract_info_once(cleaned_url, auth, network, use_impersonate=False)
    except Exception as first_exc:
        first_msg = str(first_exc)
        if has_curl_cffi() and should_retry_with_impersonate(first_msg):
            if on_status:
                on_status("检测到 TLS/连接异常，正在切换兼容传输层重试...")
            try:
                info = _extract_info_once(cleaned_url, auth, network, use_impersonate=True)
            except Exception as second_exc:
                if "unsupported url" in str(second_exc).lower():
                    if on_status:
                        on_status("yt-dlp 未直接匹配该站点，正在尝试通用网页媒体嗅探...")
                    sniffed = sniff_webpage_media(cleaned_url, network=network, on_status=on_status)
                    if sniffed is not None:
                        return sniffed
                raise
        elif "unsupported url" in first_msg.lower():
            if on_status:
                on_status("yt-dlp 未直接匹配该站点，正在尝试通用网页媒体嗅探...")
            sniffed = sniff_webpage_media(cleaned_url, network=network, on_status=on_status)
            if sniffed is not None:
                return sniffed
            raise
        else:
            raise

    # If a page returns a single-item playlist wrapper, unwrap the first entry.
    if info.get("_type") == "playlist" and info.get("entries"):
        first_entry = next((entry for entry in info["entries"] if isinstance(entry, dict)), None)
        if first_entry is not None:
            info = first_entry

    raw_formats = info.get("formats") or []
    if not raw_formats and info.get("url"):
        raw_formats = [
            {
                "format_id": str(info.get("format_id") or "direct"),
                "ext": str(info.get("ext") or "mp4"),
                "height": info.get("height"),
                "width": info.get("width"),
                "fps": info.get("fps"),
                "vcodec": info.get("vcodec") or "unknown",
                "acodec": info.get("acodec") or "unknown",
                "filesize": info.get("filesize") or info.get("filesize_approx"),
                "tbr": info.get("tbr"),
            }
        ]
    formats = build_format_options(raw_formats)

    duration_raw = info.get("duration")
    duration = int(duration_raw) if isinstance(duration_raw, (int, float)) and duration_raw >= 0 else None

    return VideoInfo(
        url=cleaned_url,
        title=str(info.get("title") or "未命名视频"),
        uploader=str(info.get("uploader") or info.get("channel") or "未知来源"),
        duration=duration,
        thumbnail_url=info.get("thumbnail"),
        extractor=str(info.get("extractor_key") or info.get("extractor") or "Web"),
        formats=formats,
    )


def _download_once(
    cleaned_url: str,
    request: DownloadRequest,
    output_dir: Path,
    use_impersonate: bool,
    on_progress: Callable[[DownloadProgress], None] | None,
    is_cancelled: Callable[[], bool] | None,
) -> Path | None:
    final_filepath: Path | None = None
    last_emit_at = 0.0

    def _check_cancel() -> None:
        if is_cancelled and is_cancelled():
            raise DownloadCancelledError("下载已取消。")

    def _progress_hook(data: dict[str, Any]) -> None:
        _check_cancel()
        nonlocal final_filepath, last_emit_at
        status = str(data.get("status") or "")
        filename = data.get("filename")
        if filename:
            final_filepath = Path(filename)

        if status == "downloading":
            now = time.monotonic()
            if now - last_emit_at < 0.08:
                return
            last_emit_at = now
            downloaded = int(data.get("downloaded_bytes") or 0)
            total = data.get("total_bytes") or data.get("total_bytes_estimate")
            total_int = int(total) if isinstance(total, (int, float)) and total > 0 else None

            if total_int:
                percent = downloaded / total_int * 100.0
            else:
                frag_idx = data.get("fragment_index")
                frag_cnt = data.get("fragment_count")
                if isinstance(frag_idx, (int, float)) and isinstance(frag_cnt, (int, float)) and frag_cnt > 0:
                    percent = float(frag_idx) / float(frag_cnt) * 100.0
                else:
                    percent = 0.0

            speed = data.get("speed")
            eta = data.get("eta")
            if on_progress:
                on_progress(
                    DownloadProgress(
                        status="downloading",
                        percent=min(max(percent, 0.0), 100.0),
                        downloaded_bytes=downloaded,
                        total_bytes=total_int,
                        speed=float(speed) if isinstance(speed, (int, float)) else None,
                        eta=int(eta) if isinstance(eta, (int, float)) else None,
                        filename=str(filename) if filename else None,
                        message="正在下载...",
                    )
                )
        elif status == "finished":
            if on_progress:
                on_progress(
                    DownloadProgress(
                        status="postprocessing",
                        percent=100.0,
                        filename=str(filename) if filename else None,
                        message="分片下载完成，正在处理/合并音视频...",
                    )
                )

    def _postprocessor_hook(data: dict[str, Any]) -> None:
        _check_cancel()
        nonlocal final_filepath
        info_dict = data.get("info_dict") or {}
        filepath = info_dict.get("filepath") or info_dict.get("_filename")
        if filepath:
            final_filepath = Path(filepath)
        if data.get("status") == "finished" and on_progress:
            on_progress(
                DownloadProgress(
                    status="postprocessing",
                    percent=100.0,
                    filename=str(final_filepath) if final_filepath else None,
                    message="正在完成封装...",
                )
            )

    ydl_opts: dict[str, Any] = {
        "format": request.format_selector,
        "outtmpl": str(output_dir / "%(title).120B [%(id)s].%(ext)s"),
        "continuedl": True,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "color": "never",
        "progress_hooks": [_progress_hook],
        "postprocessor_hooks": [_postprocessor_hook],
    }

    container = request.merge_output_format.lower().strip()
    if container in {"mp3", "m4a"}:
        ydl_opts["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": container,
                "preferredquality": "320",
            }
        ]
    elif container and container != "auto":
        ydl_opts["merge_output_format"] = container

    ffmpeg_path = resolve_ffmpeg_path()
    if ffmpeg_path:
        ydl_opts["ffmpeg_location"] = ffmpeg_path
    apply_auth_options(ydl_opts, request.auth)
    apply_network_options(ydl_opts, request.network, use_impersonate=use_impersonate)

    target_url = cleaned_url
    if request.direct_url:
        target_url = request.direct_url
        ydl_opts["format"] = "best"
        headers = dict(ydl_opts.get("http_headers") or {})
        headers.setdefault("Accept", "*/*")
        headers.setdefault("Sec-Fetch-Dest", "video")
        headers.setdefault("Sec-Fetch-Mode", "no-cors")
        if request.referer:
            headers["Referer"] = request.referer
        ydl_opts["http_headers"] = headers

    import yt_dlp

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        _check_cancel()
        info = ydl.extract_info(target_url, download=True)
        if isinstance(info, dict):
            requested = info.get("requested_downloads") or []
            if requested and isinstance(requested[0], dict) and requested[0].get("filepath"):
                final_filepath = Path(requested[0]["filepath"])
            else:
                prepared = Path(ydl.prepare_filename(info))
                if container and container != "auto":
                    merged_candidate = prepared.with_suffix(f".{container}")
                    if merged_candidate.exists():
                        final_filepath = merged_candidate
                    elif prepared.exists():
                        final_filepath = prepared
                elif prepared.exists():
                    final_filepath = prepared

    return final_filepath


def _extract_filename_from_disposition(content_disposition: str) -> str | None:
    if not content_disposition:
        return None
    utf8_match = re.search(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;\r\n]+)", content_disposition)
    if utf8_match:
        return Path(unquote(utf8_match.group(1).strip().strip('"'))).name
    plain_match = re.search(r'filename\s*=\s*"?([^";\r\n]+)"?', content_disposition)
    if plain_match:
        return Path(plain_match.group(1).strip()).name
    return None


def make_unique_filepath(output_dir: Path, filename: str) -> Path:
    """Return a non-colliding file path by appending (1), (2), ... if needed."""
    candidate = output_dir / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    counter = 1
    while True:
        numbered = output_dir / f"{stem} ({counter}){suffix}"
        if not numbered.exists():
            return numbered
        counter += 1


def _download_direct_stream(
    target_url: str,
    request: DownloadRequest,
    output_dir: Path,
    on_progress: Callable[[DownloadProgress], None] | None,
    is_cancelled: Callable[[], bool] | None,
) -> Path:
    """Stream-download a direct HTTP file URL with .part Range resume support."""
    headers = {
        "User-Agent": _DEFAULT_USER_AGENT,
        "Accept": "*/*",
        "Sec-Fetch-Dest": "video",
        "Sec-Fetch-Mode": "no-cors",
    }
    if request.referer:
        headers["Referer"] = request.referer

    prelim_name = re.sub(r'[\\/:*?"<>|]+', "_", Path(unquote(urlparse(target_url).path)).name or "")
    prelim_part = (output_dir / f"{prelim_name}.part") if (prelim_name and "." in prelim_name) else None
    resume_offset = prelim_part.stat().st_size if (prelim_part and prelim_part.exists() and prelim_part.stat().st_size > 0) else 0
    if resume_offset > 0:
        headers["Range"] = f"bytes={resume_offset}-"

    proxy = request.network.proxy.strip()
    proxies = {"http": proxy, "https": proxy} if proxy else None
    resp_status = 200

    if has_curl_cffi():
        from curl_cffi import requests as curl_requests

        resp = curl_requests.get(
            target_url,
            headers=headers,
            proxies=proxies,
            impersonate="chrome",
            stream=True,
            timeout=30,
            allow_redirects=True,
        )
        resp.raise_for_status()
        resp_status = int(resp.status_code)
        ct = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
        if ct in {"text/html", "application/xhtml+xml"}:
            resp.close()
            raise RuntimeError("目标地址返回的是网页（text/html）而非视频文件，请在清晰度列表中选择其他流或检查防盗链。")
        cd = resp.headers.get("content-disposition") or ""
        total_raw = resp.headers.get("content-length")
        total_bytes = int(total_raw) if total_raw and total_raw.isdigit() else None
        final_url = str(resp.url or target_url)
        chunk_iter = resp.iter_content(chunk_size=128 * 1024)
        close_fn = resp.close
    else:
        req = Request(target_url, headers=headers)
        resp = _urllib_urlopen(req, proxy=proxy, timeout=30)
        resp_status = int(getattr(resp, "status", 200))
        ct = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ct in {"text/html", "application/xhtml+xml"}:
            resp.close()
            raise RuntimeError("目标地址返回的是网页（text/html）而非视频文件，请在清晰度列表中选择其他流或检查防盗链。")
        cd = resp.headers.get("Content-Disposition") or ""
        total_raw = resp.headers.get("Content-Length")
        total_bytes = int(total_raw) if total_raw and total_raw.isdigit() else None
        final_url = resp.geturl() or target_url

        def _urllib_chunks():
            while True:
                data = resp.read(128 * 1024)
                if not data:
                    break
                yield data

        chunk_iter = _urllib_chunks()
        close_fn = resp.close

    # Guess the raw stream extension from Content-Type (never pretend raw video bytes are .mp3/.m4a).
    source_ext_map = {
        "video/mp4": "mp4",
        "video/webm": "webm",
        "video/quicktime": "mov",
        "video/x-matroska": "mkv",
        "audio/mpeg": "mp3",
        "audio/mp4": "m4a",
        "audio/aac": "m4a",
    }
    guessed_source_ext = source_ext_map.get(ct, "mp4")

    filename = _extract_filename_from_disposition(cd) or Path(unquote(urlparse(final_url).path)).name
    if not filename or "." not in filename:
        filename = f"video_{int(time.time())}.{guessed_source_ext}"
    filename = re.sub(r'[\\/:*?"<>|]+', "_", filename)
    dest_path = make_unique_filepath(output_dir, filename)

    resuming = bool(resume_offset > 0 and resp_status == 206 and prelim_part and prelim_part.exists())
    part_path = prelim_part if resuming else output_dir / f"{dest_path.name}.part"
    write_mode = "ab" if resuming else "wb"
    downloaded = resume_offset if resuming else 0
    if resuming and total_bytes is not None:
        total_bytes = resume_offset + total_bytes

    started_at = time.monotonic()
    session_bytes = 0
    last_emit_at = 0.0
    try:
        with part_path.open(write_mode) as fh:
            for chunk in chunk_iter:
                if is_cancelled and is_cancelled():
                    raise DownloadCancelledError("下载已取消。")
                if not chunk:
                    continue
                fh.write(chunk)
                downloaded += len(chunk)
                session_bytes += len(chunk)
                now = time.monotonic()
                if now - last_emit_at < 0.08 and (not total_bytes or downloaded < total_bytes):
                    continue
                last_emit_at = now
                elapsed = max(now - started_at, 0.001)
                speed = session_bytes / elapsed
                percent = (downloaded / total_bytes * 100.0) if total_bytes else 0.0
                eta = int((total_bytes - downloaded) / speed) if (total_bytes and speed > 0) else None
                if on_progress:
                    on_progress(
                        DownloadProgress(
                            status="downloading",
                            percent=min(max(percent, 0.0), 100.0),
                            downloaded_bytes=downloaded,
                            total_bytes=total_bytes,
                            speed=speed,
                            eta=eta,
                            filename=str(dest_path),
                            message="正在断点续传..." if resuming else "正在直链下载...",
                        )
                    )
        part_path.replace(dest_path)
    except DownloadCancelledError:
        part_path.unlink(missing_ok=True)
        raise
    finally:
        try:
            close_fn()
        except Exception:
            pass

    return _postprocess_direct_stream(dest_path, request, output_dir, on_progress)


def _postprocess_direct_stream(
    source_path: Path,
    request: DownloadRequest,
    output_dir: Path,
    on_progress: Callable[[DownloadProgress], None] | None,
) -> Path:
    """Convert or remux a directly downloaded stream when the user requested MP3/M4A or another container."""
    target_fmt = request.merge_output_format.lower().strip()
    if not target_fmt or target_fmt == "auto":
        return source_path

    current_ext = source_path.suffix.lstrip(".").lower()
    if current_ext == target_fmt:
        return source_path

    ffmpeg_path = resolve_ffmpeg_path()
    if not ffmpeg_path:
        if target_fmt in {"mp3", "m4a"}:
            raise RuntimeError("未检测到 ffmpeg，无法将直链视频转换为音频格式。")
        return source_path

    target_path = make_unique_filepath(output_dir, f"{source_path.stem}.{target_fmt}")
    if on_progress:
        on_progress(
            DownloadProgress(
                status="postprocessing",
                percent=100.0,
                filename=str(target_path),
                message=f"正在使用 ffmpeg 转换为 {target_fmt.upper()}...",
            )
        )

    if target_fmt == "mp3":
        cmd = [ffmpeg_path, "-y", "-i", str(source_path), "-vn", "-c:a", "libmp3lame", "-b:a", "320k", str(target_path)]
    elif target_fmt == "m4a":
        cmd = [ffmpeg_path, "-y", "-i", str(source_path), "-vn", "-c:a", "aac", "-b:a", "192k", str(target_path)]
    else:
        cmd = [ffmpeg_path, "-y", "-i", str(source_path), "-c", "copy", str(target_path)]

    proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0 or not target_path.exists():
        target_path.unlink(missing_ok=True)
        if target_fmt in {"mp3", "m4a"}:
            raise RuntimeError(f"ffmpeg 音频提取失败：{(proc.stderr or '').strip()[:200]}")
        return source_path

    source_path.unlink(missing_ok=True)
    return target_path


def _download_with_sniff_fallback(
    cleaned_url: str,
    request: DownloadRequest,
    output_dir: Path,
    on_progress: Callable[[DownloadProgress], None] | None,
    is_cancelled: Callable[[], bool] | None,
) -> Path | None:
    """When yt-dlp reports Unsupported URL during direct/batch download, run the sniffer fallback."""
    if on_progress:
        on_progress(
            DownloadProgress(
                status="downloading",
                percent=0.0,
                message="yt-dlp 未直接匹配，正在自动触发网页/Chrome 嗅探...",
            )
        )
    sniffed = sniff_webpage_media(
        cleaned_url,
        network=request.network,
        on_status=(
            (lambda msg: on_progress(DownloadProgress(status="downloading", percent=0.0, message=msg)))
            if on_progress
            else None
        ),
    )
    if not sniffed or not sniffed.formats or not sniffed.formats[0].direct_url:
        return None

    best_fmt = sniffed.formats[0]
    sniffed_request = DownloadRequest(
        url=request.url,
        output_dir=request.output_dir,
        format_selector="best",
        merge_output_format=request.merge_output_format,
        auth=request.auth,
        network=request.network,
        direct_url=best_fmt.direct_url,
        referer=best_fmt.referer or cleaned_url,
    )
    try:
        return _download_once(
            cleaned_url,
            sniffed_request,
            output_dir,
            use_impersonate=True,
            on_progress=on_progress,
            is_cancelled=is_cancelled,
        )
    except DownloadCancelledError:
        raise
    except Exception as exc:
        if "unsupported url" in str(exc).lower() and best_fmt.direct_url:
            return _download_direct_stream(
                best_fmt.direct_url,
                sniffed_request,
                output_dir,
                on_progress=on_progress,
                is_cancelled=is_cancelled,
            )
        raise


def download_video(
    request: DownloadRequest,
    on_progress: Callable[[DownloadProgress], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> Path | None:
    """Download and merge a video according to the DownloadRequest."""
    cleaned_url = validate_url(request.url)
    output_dir = Path(request.output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    try:
        final_filepath = _download_once(
            cleaned_url,
            request,
            output_dir,
            use_impersonate=False,
            on_progress=on_progress,
            is_cancelled=is_cancelled,
        )
    except DownloadCancelledError:
        raise
    except Exception as first_exc:
        first_msg = str(first_exc)
        if "unsupported url" in first_msg.lower():
            if request.direct_url:
                final_filepath = _download_direct_stream(
                    request.direct_url,
                    request,
                    output_dir,
                    on_progress=on_progress,
                    is_cancelled=is_cancelled,
                )
            else:
                sniffed_path = _download_with_sniff_fallback(
                    cleaned_url, request, output_dir, on_progress, is_cancelled
                )
                if sniffed_path is None:
                    raise
                final_filepath = sniffed_path
        elif has_curl_cffi() and should_retry_with_impersonate(first_msg):
            if on_progress:
                on_progress(
                    DownloadProgress(
                        status="downloading",
                        percent=0.0,
                        message="检测到 TLS/连接异常，正在切换兼容传输层重试...",
                    )
                )
            try:
                final_filepath = _download_once(
                    cleaned_url,
                    request,
                    output_dir,
                    use_impersonate=True,
                    on_progress=on_progress,
                    is_cancelled=is_cancelled,
                )
            except Exception as second_exc:
                if "unsupported url" in str(second_exc).lower():
                    if request.direct_url:
                        final_filepath = _download_direct_stream(
                            request.direct_url,
                            request,
                            output_dir,
                            on_progress=on_progress,
                            is_cancelled=is_cancelled,
                        )
                    else:
                        sniffed_path = _download_with_sniff_fallback(
                            cleaned_url, request, output_dir, on_progress, is_cancelled
                        )
                        if sniffed_path is None:
                            raise
                        final_filepath = sniffed_path
                else:
                    raise
        else:
            raise

    if on_progress:
        on_progress(
            DownloadProgress(
                status="finished",
                percent=100.0,
                filename=str(final_filepath) if final_filepath else None,
                message="下载完成",
            )
        )
    return final_filepath
