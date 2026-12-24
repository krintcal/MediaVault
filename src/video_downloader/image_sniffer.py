"""Webpage image discovery (static HTML + dynamic Chromium) and concurrent batch saving."""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse
from urllib.request import Request

from video_downloader.models import ImageBatchProgress, ImageItem, ImageScanResult, NetworkConfig
from video_downloader.sniffer import (
    _DEFAULT_USER_AGENT,
    _TITLE_RE,
    _has_curl_cffi,
    _urllib_urlopen,
    extract_meta_contents,
    find_system_chromium,
    is_antibot_challenge,
)

_IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "gif", "avif", "svg", "bmp"}
_MIME_TO_EXT = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
    "image/avif": "avif",
    "image/svg+xml": "svg",
    "image/bmp": "bmp",
}
_IMG_TAG_RE = re.compile(r"<img\b([^>]*)>", re.IGNORECASE | re.DOTALL)
_SOURCE_TAG_RE = re.compile(r"<source\b([^>]*)>", re.IGNORECASE | re.DOTALL)
_ATTR_RE = re.compile(r"""([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE)
_META_IMG_RE = re.compile(
    r"""<meta\b[^>]*?(?:property|name)\s*=\s*["'](?:og:image(?::url|:secure_url)?|twitter:image(?::src)?)["'][^>]*?\bcontent\s*=\s*["']([^"']+)["']""",
    re.IGNORECASE,
)
_BG_IMAGE_RE = re.compile(r"""background(?:-image)?\s*:\s*[^;]*?url\(\s*["']?([^"')]+)["']?\s*\)""", re.IGNORECASE)
_DIRECT_IMG_LINK_RE = re.compile(
    r"""\bhref\s*=\s*["']([^"']+?\.(?:jpg|jpeg|png|webp|gif|avif|svg)(?:\?[^"']*)?)["']""",
    re.IGNORECASE,
)


def _parse_attrs(tag_attrs: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for name, val1, val2 in _ATTR_RE.findall(tag_attrs):
        attrs[name.lower()] = html.unescape(val1 or val2).strip()
    return attrs


def _pick_best_srcset_url(srcset: str) -> str:
    """Pick the highest-resolution URL from an HTML srcset attribute."""
    best_url = ""
    best_score = -1.0
    for part in srcset.split(","):
        tokens = part.strip().split()
        if not tokens:
            continue
        url = tokens[0]
        score = 1.0
        if len(tokens) > 1:
            desc = tokens[1].lower()
            if desc.endswith("w") and desc[:-1].isdigit():
                score = float(desc[:-1])
            elif desc.endswith("x"):
                try:
                    score = float(desc[:-1]) * 1000.0
                except ValueError:
                    score = 1.0
        if score >= best_score:
            best_score = score
            best_url = url
    return best_url


def _guess_image_ext(url: str, content_type: str = "") -> str:
    ct = content_type.split(";")[0].strip().lower()
    if ct in _MIME_TO_EXT:
        return _MIME_TO_EXT[ct]
    path = urlparse(url).path.lower()
    suffix = Path(path).suffix.lstrip(".")
    if suffix == "jpeg":
        return "jpg"
    if suffix in _IMAGE_EXTS:
        return suffix
    return "jpg"


def _make_image_filename(url: str, ext: str, index: int) -> str:
    raw_name = Path(unquote(urlparse(url).path)).name
    safe = re.sub(r'[\\/:*?"<>|]+', "_", raw_name).strip("._ ")
    if not safe or len(safe) > 80:
        return f"image_{index:03d}.{ext}"
    if "." not in safe:
        return f"{safe}.{ext}"
    return safe


def _parse_int(val: str | None) -> int | None:
    if not val:
        return None
    digits = re.match(r"(\d+)", val.strip())
    return int(digits.group(1)) if digits else None


def extract_images_from_html(page_url: str, page_html: str) -> tuple[str, list[ImageItem]]:
    """Extract deduplicated image candidates from static HTML."""
    title_match = _TITLE_RE.search(page_html)
    page_title = html.unescape(title_match.group(1)).strip() if title_match else ""
    if not page_title:
        page_title = urlparse(page_url).netloc or "网页图片"

    seen: set[str] = set()
    items: list[ImageItem] = []

    def _add(raw_url: str, width: int | None = None, height: int | None = None, alt: str = "") -> None:
        cleaned = html.unescape(raw_url).strip()
        if not cleaned or cleaned.startswith(("data:", "blob:", "javascript:", "#")):
            return
        resolved = urljoin(page_url, cleaned)
        parsed = urlparse(resolved)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return
        if resolved in seen:
            return
        seen.add(resolved)
        ext = _guess_image_ext(resolved)
        filename = _make_image_filename(resolved, ext, len(items) + 1)
        items.append(
            ImageItem(
                url=resolved,
                filename=filename,
                ext=ext,
                width=width,
                height=height,
                alt=alt,
                referer=page_url,
            )
        )

    # 1. OpenGraph / Twitter hero images first (attribute-order independent via HTMLParser)
    meta_img_keys = {"og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src"}
    for meta_url in extract_meta_contents(page_html, meta_img_keys):
        _add(meta_url)

    # 2. <picture><source srcset=...>
    for attrs_raw in _SOURCE_TAG_RE.findall(page_html):
        attrs = _parse_attrs(attrs_raw)
        if "srcset" in attrs:
            best = _pick_best_srcset_url(attrs["srcset"])
            if best:
                _add(best)

    # 3. <img> tags (preferring high-res srcset / lazy attributes)
    for attrs_raw in _IMG_TAG_RE.findall(page_html):
        attrs = _parse_attrs(attrs_raw)
        w = _parse_int(attrs.get("width"))
        h = _parse_int(attrs.get("height"))
        if w is not None and h is not None and w <= 2 and h <= 2:
            continue
        alt = attrs.get("alt", "")
        candidate = ""
        if attrs.get("srcset"):
            candidate = _pick_best_srcset_url(attrs["srcset"])
        for lazy_key in ("data-original", "data-src", "data-lazy-src", "data-actualsrc", "data-url", "src"):
            if not candidate and attrs.get(lazy_key):
                candidate = attrs[lazy_key]
        if candidate:
            _add(candidate, width=w, height=h, alt=alt)

    # 4. Direct <a href="...jpg/png/webp"> links & CSS background-image
    for href in _DIRECT_IMG_LINK_RE.findall(page_html):
        _add(href)
    for bg in _BG_IMAGE_RE.findall(page_html):
        _add(bg)

    return page_title, items


def _sniff_dynamic_images(
    page_url: str,
    network: NetworkConfig | None,
    on_status: Callable[[str], None] | None,
) -> tuple[str, list[ImageItem]]:
    browser_path = find_system_chromium()
    if not browser_path:
        return "", []

    if on_status:
        on_status("正在使用本机 Chrome（轻量 CDP）多屏滚动嗅探懒加载图片...")

    from video_downloader.cdp_browser import inspect_page_via_cdp

    proxy_val = (network.proxy.strip() if network else "")
    result = inspect_page_via_cdp(
        chrome_path=browser_path,
        page_url=page_url,
        user_agent=_DEFAULT_USER_AGENT,
        proxy=proxy_val,
        scroll_steps=3,
        wait_seconds=2.5,
    )

    page_title = result.title
    if is_antibot_challenge(result.nav_status, page_title):
        raise RuntimeError(f"目标网页返回了人机验证页（HTTP {result.nav_status}），无法自动抓取图片。")

    seen: set[str] = set()
    items: list[ImageItem] = []

    for ev in result.responses:
        ct = ev.content_type.lower()
        if not ct.startswith("image/"):
            continue
        if not ev.url or ev.url in seen or not ev.url.startswith(("http://", "https://")):
            continue
        seen.add(ev.url)
        ext = _guess_image_ext(ev.url, ct)
        items.append(
            ImageItem(
                url=ev.url,
                filename=_make_image_filename(ev.url, ext, len(items) + 1),
                ext=ext,
                referer=page_url,
            )
        )

    for entry in result.dom_images:
        u = str(entry.get("url") or "")
        if not u.startswith(("http://", "https://")):
            continue
        w = int(entry.get("width") or 0) or None
        h = int(entry.get("height") or 0) or None
        if w is not None and h is not None and w <= 2 and h <= 2:
            continue
        if u in seen:
            for existing in items:
                if existing.url == u:
                    existing.width = w
                    existing.height = h
                    existing.alt = str(entry.get("alt") or "")
                    break
            continue
        seen.add(u)
        ext = _guess_image_ext(u)
        items.append(
            ImageItem(
                url=u,
                filename=_make_image_filename(u, ext, len(items) + 1),
                ext=ext,
                width=w,
                height=h,
                alt=str(entry.get("alt") or ""),
                referer=page_url,
            )
        )

    return page_title, items


def sniff_webpage_images(
    page_url: str,
    network: NetworkConfig | None = None,
    on_status: Callable[[str], None] | None = None,
) -> ImageScanResult:
    """Discover images on a webpage using static HTML + optional dynamic browser rendering."""
    cleaned = page_url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("链接格式无效，请输入以 http:// 或 https:// 开头的完整网址。")

    proxy = (network.proxy.strip() if network else "")
    proxies = {"http": proxy, "https": proxy} if proxy else None
    headers = {"User-Agent": _DEFAULT_USER_AGENT, "Referer": cleaned}

    status_code: int | None = None
    content_type = ""
    body_text = ""
    final_url = cleaned

    if on_status:
        on_status("正在拉取网页并解析图片资源...")

    if _has_curl_cffi():
        from curl_cffi import requests as curl_requests

        resp = curl_requests.get(
            cleaned,
            headers=headers,
            proxies=proxies,
            impersonate="chrome",
            timeout=20,
            allow_redirects=True,
        )
        status_code = resp.status_code
        content_type = (resp.headers.get("content-type") or "").lower()
        final_url = str(resp.url or cleaned)
        if not content_type.startswith("image/"):
            body_text = resp.text
    else:
        req = Request(cleaned, headers=headers)
        with _urllib_urlopen(req, proxy=proxy, timeout=20) as resp:
            status_code = getattr(resp, "status", None)
            content_type = (resp.headers.get("Content-Type") or "").lower()
            final_url = resp.geturl() or cleaned
            if not content_type.startswith("image/"):
                body_text = resp.read().decode("utf-8", errors="ignore")

    if content_type.startswith("image/"):
        ext = _guess_image_ext(final_url, content_type)
        fname = _make_image_filename(final_url, ext, 1)
        return ImageScanResult(
            page_url=cleaned,
            page_title=fname,
            images=[ImageItem(url=final_url, filename=fname, ext=ext, referer=cleaned)],
            source="DirectImage",
        )

    title_match = _TITLE_RE.search(body_text)
    raw_title = html.unescape(title_match.group(1)).strip() if title_match else ""
    if is_antibot_challenge(status_code, raw_title, body_text):
        raise RuntimeError(f"目标网页返回了人机验证或访问限制页（HTTP {status_code}），无法自动抓取图片。")

    page_title, static_items = extract_images_from_html(final_url, body_text)
    source = "HTML"

    enable_dynamic = True if network is None else network.enable_dynamic_sniffer
    if enable_dynamic and len(static_items) < 4:
        dyn_title, dyn_items = _sniff_dynamic_images(final_url, network, on_status)
        if dyn_title:
            page_title = dyn_title
        if dyn_items:
            merged: list[ImageItem] = list(dyn_items)
            seen_urls = {img.url for img in merged}
            for item in static_items:
                if item.url not in seen_urls:
                    merged.append(item)
                    seen_urls.add(item.url)
            static_items = merged
            source = "Chrome + HTML"

    return ImageScanResult(
        page_url=cleaned,
        page_title=page_title,
        images=static_items,
        source=source,
    )


def fetch_image_bytes(
    url: str,
    referer: str = "",
    proxy: str = "",
    timeout: int = 12,
    session=None,
) -> tuple[bytes, str]:
    """Download raw bytes and Content-Type of a single image URL cleanly without leaking sessions."""
    headers = {"User-Agent": _DEFAULT_USER_AGENT}
    if referer:
        headers["Referer"] = referer
    proxies = {"http": proxy, "https": proxy} if proxy else None

    if _has_curl_cffi():
        if session is not None:
            resp = session.get(
                url,
                headers=headers,
                proxies=proxies,
                timeout=timeout,
                allow_redirects=True,
            )
            resp.raise_for_status()
            return resp.content, (resp.headers.get("content-type") or "")

        from curl_cffi import requests as curl_requests

        with curl_requests.Session(impersonate="chrome") as temp_session:
            resp = temp_session.get(
                url,
                headers=headers,
                proxies=proxies,
                timeout=timeout,
                allow_redirects=True,
            )
            resp.raise_for_status()
            return resp.content, (resp.headers.get("content-type") or "")

    req = Request(url, headers=headers)
    with _urllib_urlopen(req, proxy=proxy, timeout=timeout) as resp:
        return resp.read(), (resp.headers.get("Content-Type") or "")


def download_images_batch(
    items: list[ImageItem],
    output_dir: Path,
    subfolder_name: str = "",
    network: NetworkConfig | None = None,
    on_progress: Callable[[ImageBatchProgress], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> tuple[int, int, Path]:
    """Concurrently download selected images into output_dir (or a clean subfolder)."""
    base_dir = Path(output_dir).expanduser().resolve()
    if subfolder_name:
        safe_sub = re.sub(r'[\\/:*?"<>|]+', "_", subfolder_name).strip("._ ")[:60]
        target_dir = base_dir / (safe_sub or "images")
    else:
        target_dir = base_dir
    target_dir.mkdir(parents=True, exist_ok=True)

    proxy = (network.proxy.strip() if network else "")
    max_workers = max(1, min((network.concurrent_fragments if network else 6), 8))
    total = len(items)
    completed = 0
    succeeded = 0
    failed = 0

    def _download_one(idx: int, item: ImageItem) -> tuple[bool, str]:
        if is_cancelled and is_cancelled():
            return False, item.filename
        data, ct = fetch_image_bytes(item.url, referer=item.referer, proxy=proxy, timeout=20)
        ext = _guess_image_ext(item.url, ct)
        stem = Path(item.filename).stem or f"image_{idx:03d}"
        safe_stem = re.sub(r'[\\/:*?"<>|]+', "_", stem)[:64] or f"image_{idx:03d}"
        dest = target_dir / f"{idx:03d}_{safe_stem}.{ext}"
        dest.write_bytes(data)
        return True, dest.name

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        future_map = {pool.submit(_download_one, idx, item): item for idx, item in enumerate(items, start=1)}
        for fut in as_completed(future_map):
            item = future_map[fut]
            if is_cancelled and is_cancelled():
                break
            try:
                ok, fname = fut.result()
                if ok:
                    succeeded += 1
                else:
                    failed += 1
            except Exception:
                failed += 1
                fname = item.filename
            completed += 1
            if on_progress:
                on_progress(
                    ImageBatchProgress(
                        completed=completed,
                        total=total,
                        succeeded=succeeded,
                        failed=failed,
                        current_file=fname,
                    )
                )

    return succeeded, failed, target_dir
