"""Lightweight Chrome DevTools Protocol (CDP) browser runner using system Chrome + websockets.

Replaces the heavy Playwright driver (~46MB) with ~150 lines of zero-bloat Python.
"""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.request import urlopen

from websockets.sync.client import connect as ws_connect


@dataclass(slots=True)
class CDPResponseEvent:
    """Captured HTTP response observed via CDP Network.responseReceived."""

    url: str
    status: int
    content_type: str
    content_disposition: str = ""


@dataclass(slots=True)
class CDPPageResult:
    """Result collected after rendering a page in headless Chrome via CDP."""

    final_url: str
    title: str
    nav_status: int | None
    responses: list[CDPResponseEvent] = field(default_factory=list)
    dom_video_urls: list[str] = field(default_factory=list)
    dom_iframe_urls: list[str] = field(default_factory=list)
    dom_images: list[dict[str, Any]] = field(default_factory=list)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for_cdp_target(
    port: int,
    proc: subprocess.Popen | None = None,
    timeout: float = 10.0,
) -> str:
    deadline = time.monotonic() + timeout
    url = f"http://127.0.0.1:{port}/json/list"
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"本机 Chrome 启动异常退出（退出码 {proc.returncode}）。")
        try:
            with urlopen(url, timeout=1.5) as resp:
                targets = json.loads(resp.read().decode("utf-8"))
            for target in targets:
                if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                    return str(target["webSocketDebuggerUrl"])
        except Exception:
            time.sleep(0.15)
    raise RuntimeError("启动本机 Chrome CDP 调试接口超时。")


def _cdp_send(ws, msg_id: int, method: str, params: dict[str, Any] | None = None) -> int:
    payload: dict[str, Any] = {"id": msg_id, "method": method}
    if params:
        payload["params"] = params
    ws.send(json.dumps(payload))
    return msg_id


def _pump_events(
    ws,
    duration: float,
    responses: list[CDPResponseEvent],
    nav_state: dict[str, Any],
    target_id: int | None = None,
    stop_on_load: bool = False,
) -> dict[str, Any] | None:
    """Drain CDP WebSocket messages for up to `duration` seconds or until `target_id` replies."""
    deadline = time.monotonic() + duration
    while time.monotonic() < deadline:
        remaining = max(0.05, deadline - time.monotonic())
        try:
            raw = ws.recv(timeout=min(remaining, 0.25))
        except TimeoutError:
            if stop_on_load and nav_state.get("loaded"):
                return None
            continue
        except Exception:
            break

        try:
            msg = json.loads(raw)
        except Exception:
            continue

        if target_id is not None and msg.get("id") == target_id:
            return msg

        method = msg.get("method")
        if method == "Page.loadEventFired":
            nav_state["loaded"] = True
            if stop_on_load:
                return None

        if method == "Network.responseReceived":
            params = msg.get("params") or {}
            resp_obj = params.get("response") or {}
            resp_url = str(resp_obj.get("url") or "")
            status = int(resp_obj.get("status") or 0)
            headers = {str(k).lower(): str(v) for k, v in (resp_obj.get("headers") or {}).items()}
            ct = headers.get("content-type", "")
            cd = headers.get("content-disposition", "")
            if params.get("type") == "Document":
                nav_state["status"] = status
                nav_state["url"] = resp_url
            if resp_url:
                responses.append(CDPResponseEvent(url=resp_url, status=status, content_type=ct, content_disposition=cd))
    return None


def inspect_page_via_cdp(
    chrome_path: str,
    page_url: str,
    user_agent: str,
    proxy: str = "",
    scroll_steps: int = 0,
    wait_seconds: float = 4.0,
) -> CDPPageResult:
    """Open `page_url` in headless system Chrome via CDP and collect network + DOM media."""
    port = _find_free_port()
    user_data_dir = Path(tempfile.mkdtemp(prefix="mediavault_cdp_"))
    args = [
        chrome_path,
        "--headless=new",
        f"--remote-debugging-port={port}",
        f"--user-data-dir={user_data_dir}",
        f"--user-agent={user_agent}",
        "--mute-audio",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-gpu",
        "--window-size=1440,900",
        "about:blank",
    ]
    if proxy:
        args.append(f"--proxy-server={proxy}")

    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    responses: list[CDPResponseEvent] = []
    nav_state: dict[str, Any] = {"status": None, "url": page_url, "loaded": False}
    title = ""
    dom_video_urls: list[str] = []
    dom_iframe_urls: list[str] = []
    dom_images: list[dict[str, Any]] = []

    try:
        ws_url = _wait_for_cdp_target(port, proc=proc, timeout=10.0)
        with ws_connect(ws_url, max_size=16 * 1024 * 1024) as ws:
            seq = 1
            _cdp_send(ws, seq, "Network.enable")
            seq += 1
            _cdp_send(ws, seq, "Page.enable")
            seq += 1
            _cdp_send(ws, seq, "Runtime.enable")
            seq += 1
            _cdp_send(ws, seq, "Page.navigate", {"url": page_url})
            seq += 1

            # Wait until Page.loadEventFired (up to max(wait_seconds, 9s)), then settle for SPA hydration.
            _pump_events(ws, max(wait_seconds, 9.0), responses, nav_state, stop_on_load=True)
            _pump_events(ws, 2.5, responses, nav_state)

            # Optional multi-step scrolling for lazy-loaded image galleries.
            for step in range(1, scroll_steps + 1):
                scroll_js = f"window.scrollTo(0, Math.min(document.body.scrollHeight, {step * 1400}));"
                _cdp_send(ws, seq, "Runtime.evaluate", {"expression": scroll_js, "returnByValue": True})
                seq += 1
                _pump_events(ws, 1.1, responses, nav_state)

            # Evaluate DOM for title, video/source/download links, iframes, and rendered images.
            eval_js = """(() => {
                const pageBase = window.location.origin + window.location.pathname + window.location.search;
                const isSelf = (u) => !u || u === window.location.href || u === pageBase || u === (window.location.origin + '/');
                const videos = [];
                for (const el of document.querySelectorAll('video, video source')) {
                    if (el.currentSrc && !isSelf(el.currentSrc)) videos.push(el.currentSrc);
                    const rawAttr = (el.getAttribute('src') || '').trim();
                    if (rawAttr && el.src && !isSelf(el.src)) videos.push(el.src);
                }
                for (const a of document.querySelectorAll('a[href]')) {
                    const href = a.href || '';
                    const text = (a.innerText || a.getAttribute('aria-label') || a.title || '').toLowerCase();
                    const cls = (a.className || '').toString().toLowerCase();
                    const isDl = a.hasAttribute('download')
                        || text.includes('download') || text.includes('下载')
                        || cls.includes('download')
                        || /\\.(mp4|m3u8|webm|mov|mkv)(\\?|$)/i.test(href);
                    if (isDl && href && !isSelf(href)) {
                        videos.push(href);
                    }
                }
                const iframes = [];
                for (const fr of document.querySelectorAll('iframe[src]')) {
                    const rawAttr = (fr.getAttribute('src') || '').trim();
                    if (rawAttr && fr.src && fr.src.startsWith('http') && !isSelf(fr.src)) {
                        iframes.push(fr.src);
                    }
                }
                const images = [];
                for (const img of document.images) {
                    const url = img.currentSrc || img.src || '';
                    if (!url || !url.startsWith('http')) continue;
                    images.push({
                        url,
                        width: img.naturalWidth || img.width || 0,
                        height: img.naturalHeight || img.height || 0,
                        alt: img.alt || ''
                    });
                }
                return {
                    title: document.title || '',
                    href: window.location.href || '',
                    videos,
                    iframes,
                    images
                };
            })()"""
            eval_id = _cdp_send(
                ws,
                seq,
                "Runtime.evaluate",
                {"expression": eval_js, "returnByValue": True},
            )
            reply = _pump_events(ws, 3.0, responses, nav_state, target_id=eval_id)
            if reply:
                val = ((reply.get("result") or {}).get("result") or {}).get("value")
                if isinstance(val, dict):
                    title = str(val.get("title") or "").strip()
                    if val.get("href"):
                        nav_state["url"] = str(val["href"])
                    dom_video_urls = [str(u) for u in (val.get("videos") or []) if isinstance(u, str)]
                    dom_iframe_urls = [str(u) for u in (val.get("iframes") or []) if isinstance(u, str)]
                    dom_images = [item for item in (val.get("images") or []) if isinstance(item, dict)]
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        shutil.rmtree(user_data_dir, ignore_errors=True)

    return CDPPageResult(
        final_url=str(nav_state.get("url") or page_url),
        title=title,
        nav_status=nav_state.get("status"),
        responses=responses,
        dom_video_urls=dom_video_urls,
        dom_iframe_urls=dom_iframe_urls,
        dom_images=dom_images,
    )
