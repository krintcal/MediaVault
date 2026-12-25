"""Persistent user settings stored in the OS application config directory."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(slots=True)
class AppSettings:
    """User preferences persisted across launches."""

    output_dir: str = ""
    container: str = "mp4"
    auth_mode: str = "none"
    auth_browser: str = ""
    cookie_file: str = ""
    proxy: str = ""
    concurrent_fragments: int = 6
    max_concurrent_downloads: int = 2
    auto_retry_once: bool = True
    watch_clipboard: bool = False
    minimize_to_tray: bool = False
    show_drop_floating: bool = False
    enable_dynamic_sniffer: bool = True
    theme: str = "obsidian"
    window_width: int = 1020
    window_height: int = 760

    def __post_init__(self) -> None:
        if not self.output_dir:
            self.output_dir = str(Path.home() / "Downloads")
        if self.concurrent_fragments < 1 or self.concurrent_fragments > 16:
            self.concurrent_fragments = 6
        if self.max_concurrent_downloads < 1 or self.max_concurrent_downloads > 3:
            self.max_concurrent_downloads = 2
        if self.theme not in {"obsidian", "frosted", "warm_film"}:
            self.theme = "obsidian"
        self.window_width = max(860, min(self.window_width, 2400))
        self.window_height = max(680, min(self.window_height, 1600))


def get_settings_path() -> Path:
    """Return the platform-appropriate settings file path."""
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "MediaVault"
    else:
        base = Path.home() / ".config" / "mediavault"
    return base / "settings.json"


def load_settings(path: Path | None = None) -> AppSettings:
    """Load persisted settings, falling back to defaults on missing/corrupt files."""
    target = path or get_settings_path()
    try:
        if not target.exists():
            return AppSettings()
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return AppSettings()
        return AppSettings(
            output_dir=str(raw.get("output_dir") or Path.home() / "Downloads"),
            container=str(raw.get("container") or "mp4"),
            auth_mode=str(raw.get("auth_mode") or "none"),
            auth_browser=str(raw.get("auth_browser") or ""),
            cookie_file=str(raw.get("cookie_file") or ""),
            proxy=str(raw.get("proxy") or ""),
            concurrent_fragments=int(raw.get("concurrent_fragments") or 6),
            max_concurrent_downloads=int(raw.get("max_concurrent_downloads") or 2),
            auto_retry_once=bool(raw.get("auto_retry_once", True)),
            watch_clipboard=bool(raw.get("watch_clipboard", False)),
            minimize_to_tray=bool(raw.get("minimize_to_tray", False)),
            show_drop_floating=bool(raw.get("show_drop_floating", False)),
            enable_dynamic_sniffer=bool(raw.get("enable_dynamic_sniffer", True)),
            theme=str(raw.get("theme") or "obsidian"),
            window_width=int(raw.get("window_width") or 1020),
            window_height=int(raw.get("window_height") or 760),
        )
    except Exception:
        return AppSettings()


def save_settings(settings: AppSettings, path: Path | None = None) -> None:
    """Persist settings to disk safely."""
    target = path or get_settings_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(asdict(settings), ensure_ascii=False, indent=2), encoding="utf-8")
