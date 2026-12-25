"""Unit tests for core video format parsing and selector logic."""

from __future__ import annotations

from pathlib import Path

import pytest

from video_downloader.downloader import (
    apply_auth_options,
    apply_network_options,
    build_format_options,
    build_format_selector,
    extract_media_from_html,
    has_curl_cffi,
    make_unique_filepath,
    resolve_ffmpeg_path,
    should_retry_with_impersonate,
    strip_ansi,
    validate_url,
)
from video_downloader.history import HistoryEntry, append_history, clear_history, load_history
from video_downloader.image_sniffer import extract_images_from_html
from video_downloader.models import AuthConfig, NetworkConfig, VideoFormat, format_bytes, format_duration
from video_downloader.settings import AppSettings, load_settings, save_settings
from video_downloader.sniffer import _is_media_response, find_system_chromium, is_antibot_challenge


def test_validate_url_accepts_http_and_https() -> None:
    assert validate_url("  https://example.com/watch?v=1  ") == "https://example.com/watch?v=1"
    assert validate_url("http://example.com/video.mp4") == "http://example.com/video.mp4"


@pytest.mark.parametrize("bad_url", ["", "   ", "ftp://example.com/a.mp4", "not-a-url"])
def test_validate_url_rejects_invalid_inputs(bad_url: str) -> None:
    with pytest.raises(ValueError):
        validate_url(bad_url)


def test_build_format_options_filters_and_sorts() -> None:
    raw = [
        {"format_id": "sb0", "ext": "mhtml", "vcodec": "none", "acodec": "none"},
        {"format_id": "140", "ext": "m4a", "vcodec": "none", "acodec": "mp4a.40.2", "tbr": 128},
        {"format_id": "18", "ext": "mp4", "height": 360, "fps": 30, "vcodec": "avc1", "acodec": "mp4a", "tbr": 500},
        {"format_id": "137", "ext": "mp4", "height": 1080, "fps": 30, "vcodec": "avc1", "acodec": "none", "tbr": 2500},
        {"format_id": "137_low", "ext": "mp4", "height": 1080, "fps": 30, "vcodec": "avc1", "acodec": "none", "tbr": 1500},
        {"format_id": "299", "ext": "mp4", "height": 1080, "fps": 60, "vcodec": "avc1", "acodec": "none", "tbr": 4200},
    ]
    formats = build_format_options(raw)
    assert [f.format_id for f in formats] == ["299", "137", "18"]
    assert "1080p 60fps" in formats[0].display_label()
    assert "音视频" in formats[2].display_label()


def test_build_format_selector_for_auto_and_specific_streams() -> None:
    assert build_format_selector(None, "mp4") == "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"
    assert build_format_selector(None, "mkv") == "bestvideo+bestaudio/best"

    muxed = VideoFormat(
        format_id="22",
        ext="mp4",
        resolution="1280x720",
        height=720,
        fps=30.0,
        vcodec="avc1",
        acodec="mp4a",
        filesize=10_000_000,
        tbr=1200.0,
        has_video=True,
        has_audio=True,
    )
    assert build_format_selector(muxed, "mp4") == "22/best"

    video_only = VideoFormat(
        format_id="137",
        ext="mp4",
        resolution="1920x1080",
        height=1080,
        fps=30.0,
        vcodec="avc1",
        acodec="none",
        filesize=25_000_000,
        tbr=2500.0,
        has_video=True,
        has_audio=False,
    )
    assert build_format_selector(video_only, "mp4") == "137+bestaudio[ext=m4a]/137+bestaudio/137"
    assert build_format_selector(video_only, "mkv") == "137+bestaudio/137"


def test_human_formatting_helpers() -> None:
    assert format_bytes(1024 * 1024 * 15) == "15.0 MB"
    assert format_duration(65) == "01:05"
    assert format_duration(3661) == "01:01:01"


def test_resolve_ffmpeg_path_finds_bundled_or_system_binary() -> None:
    ffmpeg = resolve_ffmpeg_path()
    assert ffmpeg is not None


def test_strip_ansi_removes_color_codes() -> None:
    raw = "\x1b[0;31mERROR:\x1b[0m [youtube] Sign in to confirm"
    assert strip_ansi(raw) == "ERROR: [youtube] Sign in to confirm"


def test_apply_auth_options_browser_and_cookiefile(tmp_path: Path) -> None:
    opts_none: dict = {}
    apply_auth_options(opts_none, AuthConfig(mode="none"))
    assert "cookiesfrombrowser" not in opts_none
    assert "cookiefile" not in opts_none

    opts_browser: dict = {}
    apply_auth_options(opts_browser, AuthConfig(mode="browser", browser="chrome"))
    assert opts_browser["cookiesfrombrowser"] == ("chrome",)

    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    opts_file: dict = {}
    apply_auth_options(opts_file, AuthConfig(mode="file", cookie_file=cookie_file))
    assert opts_file["cookiefile"] == str(cookie_file)


def test_network_options_and_tls_fallback_detection() -> None:
    assert has_curl_cffi() is True
    assert should_retry_with_impersonate("SSL: UNEXPECTED_EOF_WHILE_READING") is True
    assert should_retry_with_impersonate("HTTP Error 403: Forbidden") is True
    assert should_retry_with_impersonate("Video unavailable") is False

    opts: dict = {}
    apply_network_options(opts, NetworkConfig(proxy="http://127.0.0.1:7890", concurrent_fragments=6), use_impersonate=True)
    assert opts["proxy"] == "http://127.0.0.1:7890"
    assert opts["concurrent_fragment_downloads"] == 6
    assert opts["continuedl"] is True
    assert "impersonate" in opts


def test_settings_roundtrip(tmp_path: Path) -> None:
    cfg_path = tmp_path / "settings.json"
    saved = AppSettings(
        output_dir="/tmp/videos",
        container="mkv",
        auth_mode="browser",
        auth_browser="chrome",
        proxy="http://127.0.0.1:7890",
        concurrent_fragments=4,
    )
    save_settings(saved, cfg_path)
    loaded = load_settings(cfg_path)
    assert loaded == saved


def test_extract_media_from_html_sniffs_video_and_hls_urls() -> None:
    sample_html = """
    <html>
      <head>
        <title>Demo Clip</title>
        <meta property="og:video:url" content="https://cdn.example.com/media/clip.mp4?token=abc" />
      </head>
      <body>
        <video controls>
          <source src="/uploads/stream/index.m3u8" type="application/x-mpegURL" />
        </video>
      </body>
    </html>
    """
    title, formats = extract_media_from_html("https://example.com/upload/?f=demo.mp4", sample_html)
    assert title == "Demo Clip"
    direct_urls = [f.direct_url for f in formats]
    assert "https://example.com/uploads/stream/index.m3u8" in direct_urls
    assert "https://cdn.example.com/media/clip.mp4?token=abc" in direct_urls
    assert all(f.referer == "https://example.com/upload/?f=demo.mp4" for f in formats)


def test_antibot_detection_and_system_browser_discovery(monkeypatch) -> None:
    assert is_antibot_challenge(403, "Just a moment...") is True
    assert is_antibot_challenge(403, "Denied", "<div class='cf-turnstile'></div>") is True
    assert is_antibot_challenge(200, "My Video Page", "<video src='/a.mp4'></video>") is False
    # Decoupled from host Chrome installation so CI environments pass reliably.
    monkeypatch.setattr("video_downloader.sniffer.shutil.which", lambda name: "/usr/bin/chromium" if name == "chromium" else None)
    monkeypatch.setattr("video_downloader.sniffer.Path.exists", lambda _self: False)
    assert find_system_chromium() == "/usr/bin/chromium"


def test_extract_media_from_html_detects_download_button_links() -> None:
    file_share_html = """
    <html>
      <head><title>File Share</title></head>
      <body>
        <a class="btn-download" href="/get.php?id=abc123" download>Download Video</a>
      </body>
    </html>
    """
    title, formats = extract_media_from_html("https://share.example.com/upload/?f=abc.mp4", file_share_html)
    assert title == "File Share"
    assert len(formats) == 1
    assert formats[0].direct_url == "https://share.example.com/get.php?id=abc123"


def test_audio_only_format_selector() -> None:
    assert build_format_selector(None, "mp3") == "bestaudio/best"
    assert build_format_selector(None, "m4a") == "bestaudio/best"


def test_extract_images_from_html_picks_high_res_and_lazy_sources() -> None:
    gallery_html = """
    <html>
      <head>
        <title>Photo Album</title>
        <meta property="og:image" content="https://cdn.example.com/hero.jpg" />
      </head>
      <body>
        <img srcset="/img/small.jpg 400w, /img/large.jpg 1600w" alt="Landscape" />
        <img data-original="https://cdn.example.com/lazy_photo.webp" width="800" height="600" />
        <img src="/static/favicon.png" width="32" height="32" />
      </body>
    </html>
    """
    title, images = extract_images_from_html("https://gallery.example.com/post/1", gallery_html)
    assert title == "Photo Album"
    urls = [img.url for img in images]
    assert "https://cdn.example.com/hero.jpg" in urls
    assert "https://gallery.example.com/img/large.jpg" in urls
    assert "https://cdn.example.com/lazy_photo.webp" in urls
    favicon_items = [img for img in images if "favicon" in img.url]
    assert favicon_items and favicon_items[0].is_likely_icon is True


def test_is_media_response_rejects_html_even_when_url_ends_with_mp4() -> None:
    assert _is_media_response("https://play.example.com/GEbnrgw61.mp4?k=123", "text/html; charset=utf-8") is False
    assert _is_media_response("https://play.example.com/GEbnrgw61.mp4?k=123", "application/json") is False
    assert _is_media_response("https://cdn.example.com/stream/video.mp4", "video/mp4") is True
    assert _is_media_response("https://cdn.example.com/stream/index.m3u8", "application/vnd.apple.mpegurl") is True
    assert _is_media_response("https://cdn.example.com/download?id=1", "application/octet-stream", "attachment; filename=a.mp4") is True


def test_make_unique_filepath_avoids_overwriting(tmp_path: Path) -> None:
    p1 = make_unique_filepath(tmp_path, "clip.mp4")
    assert p1.name == "clip.mp4"
    p1.write_bytes(b"data")
    p2 = make_unique_filepath(tmp_path, "clip.mp4")
    assert p2.name == "clip (1).mp4"
    p2.write_bytes(b"data")
    p3 = make_unique_filepath(tmp_path, "clip.mp4")
    assert p3.name == "clip (2).mp4"


def test_history_append_load_and_clear(tmp_path: Path) -> None:
    hist_file = tmp_path / "history.json"
    append_history(
        HistoryEntry(title="Demo Video", url="https://example.com/v", filepath="/tmp/v.mp4", media_type="video"),
        hist_file,
    )
    loaded = load_history(hist_file)
    assert len(loaded) == 1
    assert loaded[0].title == "Demo Video"
    clear_history(hist_file)
    assert load_history(hist_file) == []


def test_extract_js_base_url_candidates_and_iframe_unwrapping() -> None:
    from video_downloader.sniffer import (
        extract_js_base_url_candidates,
        extract_media_from_iframe_url,
    )

    js_html = """
    <script>
      const VIDEO_BASE = "https://cdn.example.com";
      const videoUrl = `${VIDEO_BASE}/${filename}`;
    </script>
    """
    cands = extract_js_base_url_candidates(
        "https://play.wrapper.example/GEbnrgw61.mp4?k=abc",
        js_html,
    )
    assert "https://cdn.example.com/GEbnrgw61.mp4" in cands

    spa_html = """<script>const f = `https://cdn.imgso.co/${u}`;</script>"""
    spa_cands = extract_js_base_url_candidates(
        "https://imgso.co/upload/?f=ivjUTtGyl.mp4",
        spa_html,
    )
    assert "https://cdn.imgso.co/ivjUTtGyl.mp4" in spa_cands

    iframe_media = extract_media_from_iframe_url(
        "https://p.imgso.co?url=https%3A%2F%2Fcdn.imgso.co%2FivjUTtGyl.mp4&autoplay=true"
    )
    assert iframe_media == ["https://cdn.imgso.co/ivjUTtGyl.mp4"]


def test_meta_parser_handles_reversed_attribute_order() -> None:
    reversed_html = """
    <html>
      <head>
        <meta content="https://cdn.example.com/hero.jpg" property="og:image" />
        <meta content="https://cdn.example.com/clip.mp4" property="og:video:secure_url" />
      </head>
    </html>
    """
    _, images = extract_images_from_html("https://example.com/post", reversed_html)
    assert [i.url for i in images] == ["https://cdn.example.com/hero.jpg"]

    _, formats = extract_media_from_html("https://example.com/post", reversed_html)
    assert any(f.direct_url == "https://cdn.example.com/clip.mp4" for f in formats)


def test_cdp_pump_events_tracks_final_redirect_document_status() -> None:
    import json
    from video_downloader.cdp_browser import _pump_events

    class _FakeWS:
        def __init__(self) -> None:
            self._msgs = [
                json.dumps({
                    "method": "Network.responseReceived",
                    "params": {"type": "Document", "response": {"url": "https://a.test/old", "status": 302, "headers": {}}},
                }),
                json.dumps({
                    "method": "Network.responseReceived",
                    "params": {"type": "Document", "response": {"url": "https://a.test/final", "status": 403, "headers": {"content-type": "text/html"}}},
                }),
                json.dumps({"method": "Page.loadEventFired", "params": {}}),
            ]

        def recv(self, timeout=0.25):
            if not self._msgs:
                raise TimeoutError()
            return self._msgs.pop(0)

    nav_state = {"status": None, "url": "https://a.test/old", "loaded": False}
    _pump_events(_FakeWS(), 1.0, [], nav_state, stop_on_load=True)
    assert nav_state["status"] == 403
    assert nav_state["url"] == "https://a.test/final"


def test_postprocess_direct_stream_extracts_mp3_with_ffmpeg(tmp_path: Path, monkeypatch) -> None:
    from video_downloader.downloader import _postprocess_direct_stream
    from video_downloader.models import DownloadRequest

    src = tmp_path / "demo.mp4"
    src.write_bytes(b"fake-mp4-bytes")

    captured_cmd: list[str] = []

    class _FakeProc:
        returncode = 0
        stderr = ""

    def _fake_run(cmd, **_kwargs):
        captured_cmd.extend(cmd)
        Path(cmd[-1]).write_bytes(b"fake-mp3-bytes")
        return _FakeProc()

    monkeypatch.setattr("video_downloader.downloader.resolve_ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    monkeypatch.setattr("video_downloader.downloader.subprocess.run", _fake_run)

    req = DownloadRequest(
        url="https://example.com/demo",
        output_dir=tmp_path,
        format_selector="bestaudio/best",
        merge_output_format="mp3",
    )
    out = _postprocess_direct_stream(src, req, tmp_path, on_progress=None)
    assert out.suffix == ".mp3"
    assert out.exists()
    assert not src.exists()
    assert "-vn" in captured_cmd and "libmp3lame" in captured_cmd


def test_is_retryable_download_error_classification() -> None:
    from video_downloader.downloader import is_retryable_download_error

    assert is_retryable_download_error("Read timed out after 30s") is True
    assert is_retryable_download_error("HTTP Error 429: Too Many Requests") is True
    assert is_retryable_download_error("Connection reset by peer") is True
    assert is_retryable_download_error("HTTP Error 404: Not Found") is False
    assert is_retryable_download_error("ERROR: Unsupported URL: https://x.test") is False
    assert is_retryable_download_error("目标网页返回了人机验证页") is False


def test_settings_v1_fields_roundtrip_and_clamp(tmp_path: Path) -> None:
    cfg = tmp_path / "settings_v1.json"
    save_settings(
        AppSettings(
            max_concurrent_downloads=3,
            auto_retry_once=False,
            watch_clipboard=True,
        ),
        cfg,
    )
    loaded = load_settings(cfg)
    assert loaded.max_concurrent_downloads == 3
    assert loaded.auto_retry_once is False
    assert loaded.watch_clipboard is True
    assert AppSettings(max_concurrent_downloads=99).max_concurrent_downloads == 2


_QAPP = None


def _get_qapp():
    global _QAPP
    from PySide6.QtWidgets import QApplication

    if _QAPP is None:
        _QAPP = QApplication.instance() or QApplication([])
    return _QAPP


def test_download_manager_concurrency_retry_and_batch_cancel(tmp_path: Path, monkeypatch) -> None:
    from PySide6.QtCore import QObject, Signal
    from video_downloader.download_manager import DownloadManager
    from video_downloader.models import DownloadRequest

    app = _get_qapp()
    assert app is not None
    monkeypatch.setattr("video_downloader.download_manager.append_history", lambda _entry: None)

    created_workers: list[_MockWorker] = []

    class _MockWorker(QObject):
        progress = Signal(object)
        finished_ok = Signal(str)
        cancelled = Signal()
        failed = Signal(str)

        def __init__(self, req: DownloadRequest) -> None:
            super().__init__()
            self.req = req
            self.started = False
            self.was_cancelled = False
            created_workers.append(self)

        def start(self) -> None:
            self.started = True

        def cancel(self) -> None:
            self.was_cancelled = True
            self.cancelled.emit()

    mgr = DownloadManager(
        max_concurrent_downloads=2,
        auto_retry_once=True,
        worker_factory=_MockWorker,
        retry_delay_ms=0,
    )

    def _req(n: int) -> DownloadRequest:
        return DownloadRequest(url=f"https://example.com/v{n}.mp4", output_dir=tmp_path, format_selector="best")

    # 1. Enqueue 3 batch tasks with max_concurrent=2 -> only 2 start immediately.
    tasks = mgr.enqueue_batch([(f"T{i}", f"https://example.com/v{i}.mp4", "video", _req(i)) for i in (1, 2, 3)])
    assert len(created_workers) == 2
    assert tasks[0].status == "downloading"
    assert tasks[1].status == "downloading"
    assert tasks[2].status == "queued"

    # 2. First worker fails with transient timeout -> auto-retries once!
    created_workers[0].failed.emit("Read timed out")
    assert tasks[0].retry_count == 1
    assert len(created_workers) == 3  # task 3 started when slot freed, or task 1 retried

    # 3. Cancel remaining active/queued tasks -> _batch_session_ids must clear cleanly.
    for t in tasks:
        if t.status in {"downloading", "queued"}:
            mgr.cancel_task(t.task_id)
    assert mgr._batch_session_ids == set()

    # 4. Non-retryable 404 on a single task must NOT auto-retry.
    single_failed_calls: list[tuple[str, str]] = []
    mgr.single_failed.connect(lambda tid, err: single_failed_calls.append((tid, err)))
    before_count = len(created_workers)
    t4 = mgr.enqueue_single("Dead", "https://example.com/404.mp4", "video", _req(4))
    assert len(created_workers) == before_count + 1
    created_workers[-1].failed.emit("HTTP Error 404: Not Found")
    assert t4.status == "failed"
    assert t4.retry_count == 0
    assert len(single_failed_calls) == 1


def test_timestamp_parsing_and_clip_range_validation() -> None:
    from video_downloader.models import parse_timestamp_seconds, validate_clip_range

    assert parse_timestamp_seconds("") is None
    assert parse_timestamp_seconds("45") == 45.0
    assert parse_timestamp_seconds("01:20") == 80.0
    assert parse_timestamp_seconds("1：02：30.5") == 3750.5
    assert validate_clip_range("00:10", "01:00", max_duration=120) == (10.0, 60.0)
    assert validate_clip_range("", "00:30", max_duration=120) == (None, 30.0)

    with pytest.raises(ValueError):
        validate_clip_range("02:00", "01:00")
    with pytest.raises(ValueError):
        validate_clip_range("03:00", "", max_duration=120)


def test_playlist_detection_subtitles_and_auth_assist() -> None:
    from video_downloader.downloader import (
        build_subtitle_tracks,
        is_probable_playlist_url,
        is_pure_playlist_url,
        needs_browser_auth_assist,
    )

    assert is_pure_playlist_url("https://www.youtube.com/playlist?list=PL123") is True
    assert is_pure_playlist_url("https://space.bilibili.com/12345/video") is True
    assert is_pure_playlist_url("https://www.youtube.com/watch?v=abc&list=PL123") is False
    assert is_probable_playlist_url("https://www.youtube.com/watch?v=abc&list=PL123") is True
    assert is_probable_playlist_url("https://www.bilibili.com/video/BV1xx411c7mD") is False

    assert needs_browser_auth_assist("ERROR: Sign in to confirm you're not a bot") is True
    assert needs_browser_auth_assist("目标网页返回了人机验证页（HTTP 403）") is True
    assert needs_browser_auth_assist("HTTP Error 404: Not Found") is False

    tracks = build_subtitle_tracks(
        {
            "subtitles": {"en": [{"name": "English"}], "zh-Hans": [{"name": "中文（简体）"}], "live_chat": [{}]},
            "automatic_captions": {"ja": [{"name": "Japanese"}], "xx-rare": [{"name": "Rare"}]},
        }
    )
    langs = [t.lang for t in tracks]
    assert langs == ["zh-Hans", "en", "ja"]
    assert tracks[0].is_auto is False and tracks[2].is_auto is True


def test_apply_download_extras_subtitles_thumbnail_and_clip(tmp_path: Path) -> None:
    from video_downloader.downloader import apply_download_extras
    from video_downloader.models import DownloadRequest

    opts: dict = {}
    req = DownloadRequest(
        url="https://www.youtube.com/watch?v=abc",
        output_dir=tmp_path,
        format_selector="best",
        merge_output_format="mp4",
        subtitle_mode="external_srt",
        subtitle_langs=["zh-Hans", "en"],
        download_thumbnail=True,
        clip_start=15.0,
        clip_end=45.0,
    )
    apply_download_extras(opts, req)
    assert opts["writesubtitles"] is True
    assert opts["subtitleslangs"] == ["zh-Hans", "en"]
    assert opts["writethumbnail"] is True
    assert opts["force_keyframes_at_cuts"] is True
    assert callable(opts["download_ranges"])
    pp_keys = [p["key"] for p in opts["postprocessors"]]
    assert "FFmpegSubtitlesConvertor" in pp_keys
    assert "FFmpegThumbnailsConvertor" in pp_keys


def test_postprocess_direct_stream_clips_with_ffmpeg(tmp_path: Path, monkeypatch) -> None:
    from video_downloader.downloader import _postprocess_direct_stream
    from video_downloader.models import DownloadRequest

    src = tmp_path / "demo.mp4"
    src.write_bytes(b"fake-mp4")
    captured: list[str] = []

    class _FakeProc:
        returncode = 0
        stderr = ""

    def _fake_run(cmd, **_kwargs):
        captured.extend(cmd)
        Path(cmd[-1]).write_bytes(b"clipped-mp4")
        return _FakeProc()

    monkeypatch.setattr("video_downloader.downloader.resolve_ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    monkeypatch.setattr("video_downloader.downloader.subprocess.run", _fake_run)

    req = DownloadRequest(
        url="https://example.com/demo.mp4",
        output_dir=tmp_path,
        format_selector="best",
        merge_output_format="mp4",
        clip_start=12.0,
        clip_end=34.5,
    )
    out = _postprocess_direct_stream(src, req, tmp_path, on_progress=None)
    assert out.exists() and "_clip" in out.stem
    assert "-ss" in captured and "12.000" in captured
    assert "-to" in captured and "34.500" in captured


def test_v1_1_dialogs_and_advanced_drawer_smoke() -> None:
    from video_downloader.models import PlaylistEntry, PlaylistInfo
    from video_downloader.ui.dialogs import AuthAssistDialog, PlaylistPickerDialog
    from video_downloader.ui.main_window import MainWindow

    app = _get_qapp()
    assert app is not None

    pl = PlaylistInfo(
        url="https://www.youtube.com/playlist?list=PL1",
        title="Demo Course",
        uploader="Author",
        extractor="YoutubeTab",
        entries=[
            PlaylistEntry(index=1, title="Intro Python", url="https://youtu.be/1", duration=120),
            PlaylistEntry(index=2, title="Advanced Qt", url="https://youtu.be/2", duration=340),
        ],
    )
    picker = PlaylistPickerDialog(pl)
    assert len(picker.selected_entries()) == 2
    picker.search_input.setText("Qt")
    assert picker.entry_list.item(0).isHidden() is True
    assert picker.entry_list.item(1).isHidden() is False
    picker._set_visible_checked(False)
    assert len(picker.selected_entries()) == 1

    auth_dlg = AuthAssistDialog("https://example.com/v", "Sign in to confirm")
    assert auth_dlg.use_chrome_retry is False
    auth_dlg._on_retry_with_chrome()
    assert auth_dlg.use_chrome_retry is True

    w = MainWindow()
    w.video_page.subtitle_mode_combo.setCurrentIndex(1)  # external_srt
    w.video_page.save_thumb_cb.setChecked(True)
    w.video_page.clip_start_input.setText("00:10")
    assert "外挂SRT" in w.video_page.toggle_adv_btn.text()
    assert "封面" in w.video_page.toggle_adv_btn.text()
    assert "00:10" in w.video_page.toggle_adv_btn.text()
    w.close()
    picker.deleteLater()
    auth_dlg.deleteLater()
    w.deleteLater()
    app.processEvents()


def test_updater_semver_asset_matching_and_tags_fallback(monkeypatch) -> None:
    from video_downloader.updater import (
        check_for_updates,
        is_newer_version,
        parse_semver,
        pick_platform_asset_url,
    )

    assert parse_semver("v1.2.0") == (1, 2, 0)
    assert is_newer_version("1.3.0", "1.2.0") is True
    assert is_newer_version("v1.2.0", "1.2.0") is False
    assert is_newer_version("1.1.9", "1.2.0") is False

    assets = [
        {"name": "MediaVault-1.3.0-arm64.pkg", "browser_download_url": "https://dl/arm64.pkg"},
        {"name": "MediaVault-1.3.0-x86_64.pkg", "browser_download_url": "https://dl/x86_64.pkg"},
        {"name": "MediaVault-1.3.0-win64-setup.exe", "browser_download_url": "https://dl/setup.exe"},
    ]
    assert pick_platform_asset_url(assets, sys_platform="darwin", machine="arm64") == "https://dl/arm64.pkg"
    assert pick_platform_asset_url(assets, sys_platform="darwin", machine="x86_64") == "https://dl/x86_64.pkg"
    assert pick_platform_asset_url(assets, sys_platform="win32", machine="AMD64") == "https://dl/setup.exe"

    # Simulate no formal release yet (404) -> falls back cleanly to /tags.
    def _fake_fetch(url: str, proxy: str = "", timeout: int = 10):
        if url.endswith("/releases/latest"):
            return 404, {}
        return 200, [{"name": "v1.1.0"}, {"name": "v1.3.0"}]

    monkeypatch.setattr("video_downloader.updater._fetch_json", _fake_fetch)
    res = check_for_updates(current_version="1.2.0")
    assert res.has_update is True
    assert res.latest_version == "1.3.0"


def test_windows_chromium_discovery_and_v1_2_settings(tmp_path: Path, monkeypatch) -> None:
    fake_chrome = tmp_path / "Google" / "Chrome" / "Application" / "chrome.exe"
    fake_chrome.parent.mkdir(parents=True)
    fake_chrome.write_text("", encoding="utf-8")

    monkeypatch.setattr("video_downloader.sniffer.sys.platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("PROGRAMFILES", "")
    monkeypatch.setenv("PROGRAMFILES(X86)", "")
    monkeypatch.setattr("video_downloader.sniffer.shutil.which", lambda _name: None)
    assert find_system_chromium() == str(fake_chrome)

    cfg = tmp_path / "settings_v12.json"
    save_settings(AppSettings(minimize_to_tray=True, show_drop_floating=True), cfg)
    loaded = load_settings(cfg)
    assert loaded.minimize_to_tray is True
    assert loaded.show_drop_floating is True


def test_v1_2_drop_floating_and_tray_smoke() -> None:
    from PySide6.QtCore import QMimeData, QUrl
    from video_downloader.ui.main_window import MainWindow
    from video_downloader.ui.tray_drop import DropFloatingWidget, extract_dropped_urls

    app = _get_qapp()
    assert app is not None

    mime = QMimeData()
    mime.setUrls([QUrl("https://www.bilibili.com/video/BV1test"), QUrl("file:///tmp/local.txt")])
    assert extract_dropped_urls(mime) == ["https://www.bilibili.com/video/BV1test"]

    floater = DropFloatingWidget()
    floater.flash_enqueued(2)
    assert floater._flash_text == "已入队 +2"

    w = MainWindow()
    assert w.acceptDrops() is True
    assert w.settings_page.check_update_btn.text() == "检查更新"
    w._force_quit = True
    w.close()
    floater.deleteLater()
    w.deleteLater()
    app.processEvents()
