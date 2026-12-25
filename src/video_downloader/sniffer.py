"""Static HTML and dynamic Chromium-backed media sniffer fallback."""

from __future__ import annotations

import html
from html.parser import HTMLParser
import importlib.util
import os
import re
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlparse
from urllib.request import ProxyHandler, Request, build_opener

from video_downloader.models import NetworkConfig, VideoFormat, VideoInfo

_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_MEDIA_EXTS = ("mp4", "m3u8", "webm", "mov", "mkv", "mpd")
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_VIDEO_SRC_RE = re.compile(
    r"""<(?:video|source)\b[^>]*?\bsrc\s*=\s*["']([^"']+)["']""",
    re.IGNORECASE,
)
_META_VIDEO_RE = re.compile(
    r"""<meta\b[^>]*?(?:property|name)\s*=\s*["'](?:og:video(?::url|:secure_url)?|twitter:player:stream)["'][^>]*?\bcontent\s*=\s*["']([^"']+)["']""",
    re.IGNORECASE,
)
_DIRECT_MEDIA_URL_RE = re.compile(
    r"""https?://[^\s"'<>\\]+?\.(?:mp4|m3u8|webm|mov|mkv|mpd)(?:\?[^\s"'<>\\]*)?""",
    re.IGNORECASE,
)
_RELATIVE_MEDIA_URL_RE = re.compile(
    r"""["']((?:/|\./)[^\s"'<>\\]+?\.(?:mp4|m3u8|webm|mov|mkv|mpd)(?:\?[^\s"'<>\\]*)?)["']""",
    re.IGNORECASE,
)
_ANCHOR_TAG_RE = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.IGNORECASE | re.DOTALL)
_HREF_ATTR_RE = re.compile(r"""\bhref\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_IFRAME_SRC_RE = re.compile(r"""<iframe\b[^>]*?\bsrc\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_DOWNLOAD_WORD_RE = re.compile(r"(?:download|下载|获取文件)", re.IGNORECASE)
_JS_VIDEO_BASE_RE = re.compile(
    r"""(?:VIDEO_BASE|CDN_URL|BASE_URL|MEDIA_BASE|VIDEO_HOST|CDN_HOST|STREAM_BASE|VIDEO_CDN)\s*[:=]\s*["'](https?://[^"'`\s]+)["']""",
    re.IGNORECASE,
)
_JS_TEMPLATE_BASE_RE = re.compile(
    r"""`(https?://[^$`"'\s]+)/\$\{[^}]+\}`""",
    re.IGNORECASE,
)
_VIDEO_FETCH_HEADERS = {
    "User-Agent": _DEFAULT_USER_AGENT,
    "Accept": "*/*",
    "Sec-Fetch-Dest": "video",
    "Sec-Fetch-Mode": "no-cors",
}
_ANTIBOT_TITLE_MARKERS = (
    "just a moment",
    "attention required",
    "verify you are human",
    "security check",
    "access denied",
    "ddos-guard",
    "请完成安全验证",
)
_ANTIBOT_HTML_MARKERS = (
    "cf-turnstile",
    "challenges.cloudflare.com",
    "g-recaptcha",
    "hcaptcha.com",
    "_cf_chl_opt",
)


def _urllib_urlopen(req: Request, proxy: str = "", timeout: int = 20):
    """Open a urllib Request honoring an optional HTTP/HTTPS proxy."""
    if proxy:
        opener = build_opener(ProxyHandler({"http": proxy, "https": proxy}))
        return opener.open(req, timeout=timeout)
    opener = build_opener()
    return opener.open(req, timeout=timeout)


class _MetaTagParser(HTMLParser):
    """Attribute-order-independent <meta> tag extractor."""

    def __init__(self, target_keys: set[str]) -> None:
        super().__init__()
        self._targets = target_keys
        self.values: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "meta":
            return
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs if k}
        key = (attr_map.get("property") or attr_map.get("name") or "").lower()
        content = attr_map.get("content", "")
        if key in self._targets and content:
            self.values.append(html.unescape(content))


def extract_meta_contents(page_html: str, target_keys: set[str]) -> list[str]:
    """Extract `content` values of <meta> tags matching `target_keys` in any attribute order."""
    parser = _MetaTagParser(target_keys)
    try:
        parser.feed(page_html)
    except Exception:
        pass
    return parser.values


def _has_curl_cffi() -> bool:
    return importlib.util.find_spec("curl_cffi") is not None


def find_system_chromium() -> str | None:
    """Locate an already-installed Chromium-based browser on macOS, Windows, or Linux."""
    candidates: list[Path] = []
    if sys.platform == "darwin":
        candidates.extend(
            [
                Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
                Path("/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"),
                Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
            ]
        )
    elif sys.platform == "win32":
        win_roots = [
            os.environ.get("PROGRAMFILES", ""),
            os.environ.get("PROGRAMFILES(X86)", ""),
            os.environ.get("LOCALAPPDATA", ""),
        ]
        rel_bins = (
            Path("Google/Chrome/Application/chrome.exe"),
            Path("Microsoft/Edge/Application/msedge.exe"),
            Path("BraveSoftware/Brave-Browser/Application/brave.exe"),
            Path("Chromium/Application/chrome.exe"),
        )
        for root in win_roots:
            if not root:
                continue
            for rel in rel_bins:
                candidates.append(Path(root) / rel)

    for path in candidates:
        if path.exists():
            return str(path)

    for binary in ("google-chrome", "chrome", "msedge", "chromium", "chromium-browser", "microsoft-edge"):
        found = shutil.which(binary)
        if found:
            return found
    return None


def _guess_media_ext(url: str, content_type: str = "") -> str:
    ct = content_type.lower()
    if "mpegurl" in ct:
        return "m3u8"
    if "dash+xml" in ct:
        return "mpd"
    if "video/webm" in ct:
        return "webm"
    if "video/quicktime" in ct:
        return "mov"
    path = urlparse(url).path.lower()
    for ext in _MEDIA_EXTS:
        if path.endswith(f".{ext}"):
            return ext
    return "mp4"


def is_antibot_challenge(status_code: int | None, title: str, body_html: str = "") -> bool:
    """Detect whether a webpage returned an anti-bot or CAPTCHA challenge."""
    lower_title = title.lower().strip()
    if any(marker in lower_title for marker in _ANTIBOT_TITLE_MARKERS):
        return True
    if status_code in {403, 429, 503}:
        lower_body = body_html[:16000].lower()
        if any(marker in lower_body for marker in _ANTIBOT_HTML_MARKERS):
            return True
    return False


_NON_MEDIA_CONTENT_TYPES = (
    "text/html",
    "application/xhtml",
    "text/css",
    "text/javascript",
    "application/javascript",
    "application/x-javascript",
    "application/json",
    "image/",
    "font/",
)


def _strip_fragment(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(fragment="").geturl()


def _extract_media_filename_from_url(page_url: str) -> str | None:
    """Extract a media filename (e.g. abc.mp4) from URL path, hash fragment, or query params."""
    parsed = urlparse(page_url)
    candidates: list[str] = []
    if parsed.path:
        candidates.append(Path(unquote(parsed.path)).name)
    if parsed.fragment:
        frag_path = parsed.fragment.split("?", 1)[0]
        candidates.append(Path(unquote(frag_path)).name)
    qs = parse_qs(parsed.query)
    for key in ("f", "file", "v", "video", "id", "name"):
        for val in qs.get(key, []):
            candidates.append(Path(unquote(val)).name)
    for name in candidates:
        lower = name.lower()
        if any(lower.endswith(f".{ext}") for ext in _MEDIA_EXTS):
            return name
    return None


def extract_js_base_url_candidates(page_url: str, page_html: str) -> list[str]:
    """Construct candidate direct media URLs when JS combines a CDN base constant with the page's filename."""
    filename = _extract_media_filename_from_url(page_url)
    if not filename:
        return []
    bases: list[str] = []
    for pattern in (_JS_VIDEO_BASE_RE, _JS_TEMPLATE_BASE_RE):
        for match in pattern.findall(page_html):
            base = html.unescape(match).strip().rstrip("/")
            if base.startswith(("http://", "https://")) and base not in bases:
                bases.append(base)
    results: list[str] = []
    page_no_frag = _strip_fragment(page_url)
    for base in bases:
        cand = f"{base}/{filename}"
        if cand != page_url and _strip_fragment(cand) != page_no_frag and cand not in results:
            results.append(cand)
    return results


def extract_media_from_iframe_url(iframe_url: str) -> list[str]:
    """Unwrap direct media URLs embedded in player iframe query parameters (e.g. ?url=...&fallback=...)."""
    parsed = urlparse(iframe_url)
    qs = parse_qs(parsed.query)
    found: list[str] = []
    for key in ("url", "src", "file", "video", "fallback", "stream", "media"):
        for val in qs.get(key, []):
            cand = unquote(val).strip()
            if not cand.startswith(("http://", "https://")):
                continue
            cand_path = urlparse(cand).path.lower()
            if any(cand_path.endswith(f".{ext}") for ext in _MEDIA_EXTS) and cand not in found:
                found.append(cand)
    return found


def _probe_direct_media_url(
    url: str,
    referer: str = "",
    proxies: dict[str, str] | None = None,
) -> tuple[bool, str, str]:
    """Verify whether `url` serves an actual media stream when requested with browser video headers."""
    headers = dict(_VIDEO_FETCH_HEADERS)
    headers["Range"] = "bytes=0-1023"
    if referer:
        headers["Referer"] = referer
    try:
        if _has_curl_cffi():
            from curl_cffi import requests as curl_requests

            resp = curl_requests.get(
                url,
                headers=headers,
                proxies=proxies,
                impersonate="chrome",
                timeout=10,
                allow_redirects=True,
            )
            status = resp.status_code
            ct = (resp.headers.get("content-type") or "").lower()
            cd = resp.headers.get("content-disposition") or ""
            final = str(resp.url or url)
        else:
            proxy_str = (proxies or {}).get("https") or (proxies or {}).get("http") or ""
            req = Request(url, headers=headers)
            with _urllib_urlopen(req, proxy=proxy_str, timeout=10) as resp:
                status = getattr(resp, "status", 200)
                ct = (resp.headers.get("Content-Type") or "").lower()
                cd = resp.headers.get("Content-Disposition") or ""
                final = resp.geturl() or url
        if status in {200, 206} and _is_media_response(final, ct, cd):
            return True, final, ct
    except Exception:
        return False, url, ""
    return False, url, ""


def _is_media_response(url: str, content_type: str, content_disposition: str = "") -> bool:
    ct = content_type.split(";")[0].strip().lower()
    if any(ct.startswith(bad) for bad in _NON_MEDIA_CONTENT_TYPES):
        return False
    if ct.startswith("video/") or "mpegurl" in ct or "dash+xml" in ct:
        return True
    if "attachment" in content_disposition.lower():
        return True
    path = urlparse(url).path.lower()
    if any(path.endswith(f".{ext}") for ext in _MEDIA_EXTS):
        # Only trust extension-based matching when Content-Type is empty or binary/stream.
        return not ct or ct == "application/octet-stream" or ct == "binary/octet-stream"
    return False


def _extract_download_anchor_urls(page_url: str, page_html: str) -> list[str]:
    """Extract likely file-download <a href=...> URLs from file-sharing pages."""
    results: list[str] = []
    for attrs, inner_html in _ANCHOR_TAG_RE.findall(page_html):
        href_match = _HREF_ATTR_RE.search(attrs)
        if not href_match:
            continue
        raw_href = html.unescape(href_match.group(1)).strip()
        if not raw_href or raw_href.startswith(("#", "javascript:", "mailto:", "blob:", "data:")):
            continue

        has_download_attr = bool(re.search(r"\bdownload\b", attrs, re.IGNORECASE))
        plain_text = re.sub(r"<[^>]+>", " ", inner_html)
        looks_like_download_btn = bool(
            has_download_attr
            or _DOWNLOAD_WORD_RE.search(plain_text)
            or _DOWNLOAD_WORD_RE.search(attrs)
            or any(token in raw_href.lower() for token in ("download", "dl=", ".mp4", ".mkv", ".webm", ".mov"))
        )
        if not looks_like_download_btn:
            continue

        resolved = urljoin(page_url, raw_href)
        parsed = urlparse(resolved)
        if parsed.scheme in {"http", "https"} and parsed.netloc and resolved != page_url:
            results.append(resolved)
    return results


def extract_media_from_html(page_url: str, page_html: str) -> tuple[str, list[VideoFormat]]:
    """Extract embedded direct video/HLS URLs from raw HTML."""
    title_match = _TITLE_RE.search(page_html)
    title = html.unescape(title_match.group(1)).strip() if title_match else ""
    if not title:
        title = Path(urlparse(page_url).path).name or urlparse(page_url).netloc or "网页视频"

    normalized_html = page_html.replace("\\/", "/")
    raw_candidates: list[str] = []
    meta_video_keys = {"og:video", "og:video:url", "og:video:secure_url", "twitter:player:stream"}
    for match in extract_meta_contents(page_html, meta_video_keys):
        candidate = match.strip()
        if not candidate or candidate.startswith(("blob:", "data:")):
            continue
        resolved = urljoin(page_url, candidate)
        parsed = urlparse(resolved)
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            raw_candidates.append(resolved)

    for pattern in (_VIDEO_SRC_RE, _DIRECT_MEDIA_URL_RE, _RELATIVE_MEDIA_URL_RE):
        for match in pattern.findall(normalized_html):
            candidate = html.unescape(match).strip()
            if not candidate or candidate.startswith("blob:") or candidate.startswith("data:"):
                continue
            resolved = urljoin(page_url, candidate)
            parsed = urlparse(resolved)
            if parsed.scheme in {"http", "https"} and parsed.netloc:
                raw_candidates.append(resolved)

    raw_candidates.extend(_extract_download_anchor_urls(page_url, page_html))

    seen: set[str] = set()
    formats: list[VideoFormat] = []
    for idx, media_url in enumerate(raw_candidates, start=1):
        if media_url in seen or media_url == page_url:
            continue
        seen.add(media_url)
        ext = _guess_media_ext(media_url)
        note = "HLS 嗅探流" if ext == "m3u8" else "网页嗅探直链"
        formats.append(
            VideoFormat(
                format_id=f"sniff_{idx}",
                ext="mp4" if ext == "m3u8" else ext,
                resolution="原画质",
                height=None,
                fps=None,
                vcodec="unknown",
                acodec="unknown",
                filesize=None,
                tbr=None,
                has_video=True,
                has_audio=True,
                note=note,
                direct_url=media_url,
                referer=page_url,
            )
        )
    return title, formats


def sniff_dynamic_browser_media(
    page_url: str,
    network: NetworkConfig | None = None,
    on_status: Callable[[str], None] | None = None,
) -> VideoInfo | None:
    """Load a JS-rendered page in headless system Chromium via lightweight CDP and sniff media."""
    browser_path = find_system_chromium()
    if not browser_path:
        if on_status:
            on_status("未检测到本机 Chrome/Edge/Brave，跳过动态浏览器嗅探。")
        return None

    if on_status:
        on_status("静态 HTML 未发现直链，正在启动本机 Chrome（轻量 CDP）动态嗅探媒体流...")

    from video_downloader.cdp_browser import inspect_page_via_cdp

    proxy_val = (network.proxy.strip() if network else "")
    result = inspect_page_via_cdp(
        chrome_path=browser_path,
        page_url=page_url,
        user_agent=_DEFAULT_USER_AGENT,
        proxy=proxy_val,
        scroll_steps=0,
        wait_seconds=4.2,
    )

    page_title = result.title
    if is_antibot_challenge(result.nav_status, page_title):
        if on_status:
            on_status(f"动态嗅探诊断：HTTP {result.nav_status}，页面标题「{page_title}」（人机验证/访问受限）。")
        raise RuntimeError(
            f"目标网页返回了人机验证或访问限制页（HTTP {result.nav_status}，标题：{page_title or '未知'}），无法自动抓取。"
        )

    discovered: list[tuple[str, str]] = []
    seen_urls: set[str] = set()

    for ev in result.responses:
        if not ev.url or ev.url in seen_urls or ev.url.startswith(("blob:", "data:")):
            continue
        if ev.status >= 400:
            continue
        if _is_media_response(ev.url, ev.content_type, ev.content_disposition):
            seen_urls.add(ev.url)
            discovered.append((ev.url, ev.content_type))

    page_no_frag = _strip_fragment(page_url)
    final_no_frag = _strip_fragment(result.final_url)

    for raw in result.dom_video_urls:
        raw_no_frag = _strip_fragment(raw)
        if (
            raw.startswith(("http://", "https://"))
            and raw not in seen_urls
            and raw_no_frag not in {page_no_frag, final_no_frag}
        ):
            seen_urls.add(raw)
            discovered.append((raw, ""))

    # Inspect rendered iframe players (e.g. React SPAs that mount <iframe src="https://p.host?url=https://cdn.../a.mp4">).
    for iframe_url in result.dom_iframe_urls[:4]:
        for unwrapped in extract_media_from_iframe_url(iframe_url):
            if unwrapped not in seen_urls:
                seen_urls.add(unwrapped)
                discovered.append((unwrapped, ""))

    if not discovered and result.dom_iframe_urls:
        proxies = {"http": proxy_val, "https": proxy_val} if proxy_val else None
        for iframe_url in result.dom_iframe_urls[:2]:
            try:
                if _has_curl_cffi():
                    from curl_cffi import requests as curl_requests

                    i_resp = curl_requests.get(
                        iframe_url,
                        headers={"User-Agent": _DEFAULT_USER_AGENT, "Referer": result.final_url},
                        proxies=proxies,
                        impersonate="chrome",
                        timeout=10,
                        allow_redirects=True,
                    )
                    if i_resp.status_code < 400:
                        _, iframe_formats = extract_media_from_html(iframe_url, i_resp.text)
                        for fmt in iframe_formats:
                            if fmt.direct_url and fmt.direct_url not in seen_urls:
                                seen_urls.add(fmt.direct_url)
                                discovered.append((fmt.direct_url, ""))
            except Exception:
                continue

    if on_status:
        on_status(f"动态嗅探完成：页面标题「{page_title or '无'}」，共捕获 {len(discovered)} 条媒体流。")

    if not discovered:
        return None

    formats: list[VideoFormat] = []
    # Sort real network-verified video/HLS streams before generic DOM guesses.
    discovered.sort(
        key=lambda item: (
            1 if (item[1].lower().startswith("video/") or "mpegurl" in item[1].lower() or "dash+xml" in item[1].lower()) else 0,
            1 if ".m3u8" in item[0].lower() or ".mp4" in item[0].lower() else 0,
        ),
        reverse=True,
    )
    for idx, (media_url, ct) in enumerate(discovered, start=1):
        ext = _guess_media_ext(media_url, ct)
        host = urlparse(media_url).netloc
        kind = "动态嗅探 HLS" if ext == "m3u8" else "动态嗅探视频流"
        note = f"{kind} ({host})" if host else kind
        formats.append(
            VideoFormat(
                format_id=f"dyn_{idx}",
                ext="mp4" if ext == "m3u8" else ext,
                resolution="原画质",
                height=None,
                fps=None,
                vcodec="unknown",
                acodec="unknown",
                filesize=None,
                tbr=None,
                has_video=True,
                has_audio=True,
                note=note,
                direct_url=media_url,
                referer=page_url,
            )
        )

    title = page_title or Path(urlparse(page_url).path).name or urlparse(page_url).netloc or "网页视频"
    return VideoInfo(
        url=page_url,
        title=title,
        uploader=urlparse(page_url).netloc or "Web",
        duration=None,
        thumbnail_url=None,
        extractor="BrowserSniffer",
        formats=formats,
    )


def sniff_webpage_media(
    page_url: str,
    network: NetworkConfig | None = None,
    on_status: Callable[[str], None] | None = None,
) -> VideoInfo | None:
    """Try static HTML sniffing first, with diagnostics and dynamic Chrome fallback."""
    proxy = (network.proxy.strip() if network else "")
    proxies = {"http": proxy, "https": proxy} if proxy else None
    headers = {"User-Agent": _DEFAULT_USER_AGENT, "Referer": page_url}

    status_code: int | None = None
    content_type = ""
    body_text = ""
    final_url = page_url

    if _has_curl_cffi():
        from curl_cffi import requests as curl_requests

        resp = curl_requests.get(
            page_url,
            headers=headers,
            proxies=proxies,
            impersonate="chrome",
            timeout=20,
            allow_redirects=True,
        )
        status_code = resp.status_code
        content_type = (resp.headers.get("content-type") or "").lower()
        final_url = str(resp.url or page_url)
        if not (content_type.startswith("video/") or "mpegurl" in content_type):
            body_text = resp.text
    else:
        req = Request(page_url, headers=headers)
        with _urllib_urlopen(req, proxy=proxy, timeout=20) as resp:
            status_code = getattr(resp, "status", None)
            content_type = (resp.headers.get("Content-Type") or "").lower()
            final_url = resp.geturl() or page_url
            if not (content_type.startswith("video/") or "mpegurl" in content_type):
                body_text = resp.read().decode("utf-8", errors="ignore")

    if content_type.startswith("video/") or "mpegurl" in content_type:
        ext = _guess_media_ext(final_url, content_type)
        title = Path(urlparse(final_url).path).stem or "网页视频"
        return VideoInfo(
            url=page_url,
            title=title,
            uploader=urlparse(final_url).netloc or "Web",
            duration=None,
            thumbnail_url=None,
            extractor="DirectMedia",
            formats=[
                VideoFormat(
                    format_id="direct_1",
                    ext="mp4" if ext == "m3u8" else ext,
                    resolution="原画质",
                    height=None,
                    fps=None,
                    vcodec="unknown",
                    acodec="unknown",
                    filesize=None,
                    tbr=None,
                    has_video=True,
                    has_audio=True,
                    note="直链视频",
                    direct_url=final_url,
                    referer=page_url,
                )
            ],
        )

    title_match = _TITLE_RE.search(body_text)
    raw_title = html.unescape(title_match.group(1)).strip() if title_match else ""
    short_title = (raw_title[:60] + "...") if len(raw_title) > 60 else (raw_title or "无标题")

    if on_status:
        on_status(f"静态嗅探诊断：HTTP {status_code or '?'}，类型 {content_type.split(';')[0] or '未知'}，标题「{short_title}」")

    if is_antibot_challenge(status_code, raw_title, body_text):
        raise RuntimeError(
            f"目标网页返回了人机验证或访问限制页（HTTP {status_code}，标题：{short_title}），无法自动抓取。"
        )

    if status_code in {404, 410}:
        raise RuntimeError(f"目标页面不存在或资源已失效（HTTP {status_code}）。")

    # Some video CDNs return an HTML wrapper for document requests, but serve the actual video
    # when requested with browser <video> headers (Sec-Fetch-Dest: video).
    if any(urlparse(final_url).path.lower().endswith(f".{ext}") for ext in _MEDIA_EXTS):
        ok, media_url, media_ct = _probe_direct_media_url(final_url, referer=page_url, proxies=proxies)
        if ok:
            ext = _guess_media_ext(media_url, media_ct)
            title = Path(urlparse(media_url).path).stem or "网页视频"
            return VideoInfo(
                url=page_url,
                title=title,
                uploader=urlparse(media_url).netloc or "Web",
                duration=None,
                thumbnail_url=None,
                extractor="DirectMedia",
                formats=[
                    VideoFormat(
                        format_id="direct_1",
                        ext="mp4" if ext == "m3u8" else ext,
                        resolution="原画质",
                        height=None,
                        fps=None,
                        vcodec="unknown",
                        acodec="unknown",
                        filesize=None,
                        tbr=None,
                        has_video=True,
                        has_audio=True,
                        note="直链视频",
                        direct_url=media_url,
                        referer=page_url,
                    )
                ],
            )

    title, formats = extract_media_from_html(final_url, body_text)
    if formats:
        return VideoInfo(
            url=page_url,
            title=title,
            uploader=urlparse(final_url).netloc or "Web",
            duration=None,
            thumbnail_url=None,
            extractor="HTMLSniffer",
            formats=formats,
        )

    # Check JS CDN base-URL patterns (e.g. const VIDEO_BASE = "https://cdn..."; `${VIDEO_BASE}/${filename}`),
    # verifying each candidate with a real Range + Sec-Fetch-Dest: video probe to avoid false positives.
    js_base_candidates = extract_js_base_url_candidates(final_url, body_text)
    verified_js_formats: list[VideoFormat] = []
    for idx, cand in enumerate(js_base_candidates[:4], start=1):
        ok, verified_url, verified_ct = _probe_direct_media_url(cand, referer=final_url, proxies=proxies)
        if ok:
            ext = _guess_media_ext(verified_url, verified_ct)
            verified_js_formats.append(
                VideoFormat(
                    format_id=f"sniff_js_{idx}",
                    ext="mp4" if ext == "m3u8" else ext,
                    resolution="原画质",
                    height=None,
                    fps=None,
                    vcodec="unknown",
                    acodec="unknown",
                    filesize=None,
                    tbr=None,
                    has_video=True,
                    has_audio=True,
                    note="脚本嗅探直链",
                    direct_url=verified_url,
                    referer=final_url,
                )
            )
    if verified_js_formats:
        return VideoInfo(
            url=page_url,
            title=title,
            uploader=urlparse(final_url).netloc or "Web",
            duration=None,
            thumbnail_url=None,
            extractor="HTMLSniffer",
            formats=verified_js_formats,
        )

    # Check embedded <iframe> players (1 level deep) before launching dynamic Chrome.
    for raw_iframe in _IFRAME_SRC_RE.findall(body_text)[:3]:
        iframe_url = urljoin(final_url, html.unescape(raw_iframe).strip())
        if not iframe_url.startswith(("http://", "https://")) or iframe_url == final_url:
            continue
        try:
            if _has_curl_cffi():
                from curl_cffi import requests as curl_requests

                i_resp = curl_requests.get(
                    iframe_url,
                    headers={"User-Agent": _DEFAULT_USER_AGENT, "Referer": final_url},
                    proxies=proxies,
                    impersonate="chrome",
                    timeout=12,
                    allow_redirects=True,
                )
                iframe_html = i_resp.text if i_resp.status_code < 400 else ""
            else:
                iframe_html = ""
            if iframe_html:
                _, iframe_formats = extract_media_from_html(iframe_url, iframe_html)
                if iframe_formats:
                    return VideoInfo(
                        url=page_url,
                        title=title,
                        uploader=urlparse(final_url).netloc or "Web",
                        duration=None,
                        thumbnail_url=None,
                        extractor="IframeSniffer",
                        formats=iframe_formats,
                    )
        except Exception:
            continue

    # Fallback to dynamic Chromium sniffing for JS-rendered players (if enabled).
    if network is not None and not network.enable_dynamic_sniffer:
        return None
    return sniff_dynamic_browser_media(final_url, network=network, on_status=on_status)
