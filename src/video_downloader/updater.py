"""In-app GitHub Releases update checker with semantic version comparison."""

from __future__ import annotations

import json
import platform
import re
import sys
from dataclasses import dataclass
from urllib.request import Request

from video_downloader import __version__
from video_downloader.sniffer import _DEFAULT_USER_AGENT, _has_curl_cffi, _urllib_urlopen

DEFAULT_GITHUB_REPO = "krintcal/MediaVault"


@dataclass(slots=True)
class UpdateCheckResult:
    """Outcome of checking GitHub Releases / tags for a newer MediaVault version."""

    current_version: str
    latest_version: str
    has_update: bool
    release_url: str
    release_notes: str = ""
    download_url: str = ""


def parse_semver(version: str) -> tuple[int, ...]:
    """Parse a tag/version like 'v1.2.0' or '1.2.0-rc1' into a comparable integer tuple."""
    cleaned = (version or "").strip().lstrip("vV")
    nums = [int(tok) for tok in re.findall(r"\d+", cleaned.split("-", 1)[0])]
    return tuple(nums) if nums else (0,)


def is_newer_version(latest: str, current: str) -> bool:
    """Return True if semantic version `latest` is strictly greater than `current`."""
    a = list(parse_semver(latest))
    b = list(parse_semver(current))
    max_len = max(len(a), len(b))
    a.extend([0] * (max_len - len(a)))
    b.extend([0] * (max_len - len(b)))
    return tuple(a) > tuple(b)


def pick_platform_asset_url(assets: list[dict], sys_platform: str | None = None, machine: str | None = None) -> str:
    """Choose the best installer download URL from a GitHub Release assets list."""
    plat = (sys_platform or sys.platform).lower()
    arch = (machine or platform.machine() or "").lower()

    best_fallback = ""
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "").lower()
        dl = str(asset.get("browser_download_url") or "")
        if not dl:
            continue
        if plat == "darwin" and name.endswith(".pkg"):
            if ("arm64" in arch and "arm64" in name) or ("x86_64" in arch and "x86_64" in name):
                return dl
            if not best_fallback:
                best_fallback = dl
        elif plat == "win32" and (name.endswith(".exe") or name.endswith(".zip")):
            if name.endswith(".exe"):
                return dl
            if not best_fallback:
                best_fallback = dl
    return best_fallback


def _fetch_json(url: str, proxy: str = "", timeout: int = 10) -> tuple[int, object]:
    headers = {
        "User-Agent": _DEFAULT_USER_AGENT,
        "Accept": "application/vnd.github+json",
    }
    proxies = {"http": proxy, "https": proxy} if proxy else None
    if _has_curl_cffi():
        from curl_cffi import requests as curl_requests

        resp = curl_requests.get(url, headers=headers, proxies=proxies, impersonate="chrome", timeout=timeout)
        if resp.status_code == 404:
            return 404, {}
        resp.raise_for_status()
        return resp.status_code, resp.json()

    req = Request(url, headers=headers)
    try:
        with _urllib_urlopen(req, proxy=proxy, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
            body = resp.read().decode("utf-8", errors="ignore")
            return status, json.loads(body)
    except Exception as exc:
        if "404" in str(exc):
            return 404, {}
        raise


def check_for_updates(
    repo: str = DEFAULT_GITHUB_REPO,
    current_version: str = __version__,
    proxy: str = "",
) -> UpdateCheckResult:
    """Query GitHub Releases (falling back to tags) to check if a newer version exists."""
    latest_url = f"https://api.github.com/repos/{repo}/releases/latest"
    repo_releases_page = f"https://github.com/{repo}/releases"

    status, data = _fetch_json(latest_url, proxy=proxy)
    if status == 200 and isinstance(data, dict) and data.get("tag_name"):
        latest_tag = str(data["tag_name"]).strip()
        latest_ver = latest_tag.lstrip("vV")
        html_url = str(data.get("html_url") or repo_releases_page)
        notes = str(data.get("body") or "").strip()
        assets = data.get("assets") if isinstance(data.get("assets"), list) else []
        dl_url = pick_platform_asset_url(assets) or html_url
        return UpdateCheckResult(
            current_version=current_version,
            latest_version=latest_ver,
            has_update=is_newer_version(latest_ver, current_version),
            release_url=html_url,
            release_notes=notes,
            download_url=dl_url,
        )

    # Fallback: repository has tags pushed but no formal Release yet.
    tags_status, tags_data = _fetch_json(f"https://api.github.com/repos/{repo}/tags", proxy=proxy)
    if tags_status == 200 and isinstance(tags_data, list) and tags_data:
        valid_tags = [str(item.get("name") or "") for item in tags_data if isinstance(item, dict) and item.get("name")]
        if valid_tags:
            best_tag = max(valid_tags, key=parse_semver)
            latest_ver = best_tag.lstrip("vV")
            return UpdateCheckResult(
                current_version=current_version,
                latest_version=latest_ver,
                has_update=is_newer_version(latest_ver, current_version),
                release_url=f"https://github.com/{repo}/releases/tag/{best_tag}",
                release_notes="",
                download_url=repo_releases_page,
            )

    return UpdateCheckResult(
        current_version=current_version,
        latest_version=current_version,
        has_update=False,
        release_url=repo_releases_page,
    )
