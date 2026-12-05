"""Persistent download history storage for MediaVault."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from video_downloader.settings import get_settings_path

MAX_HISTORY_ITEMS = 100


@dataclass(slots=True)
class HistoryEntry:
    """Represents a completed video, audio, or image-batch download."""

    title: str
    url: str
    filepath: str
    media_type: str  # "video", "audio", "images"
    timestamp: str = ""

    def __post_init__(self) -> None:
        if not self.timestamp:
            self.timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_history_path() -> Path:
    return get_settings_path().parent / "history.json"


def load_history(path: Path | None = None) -> list[HistoryEntry]:
    target = path or get_history_path()
    try:
        if not target.exists():
            return []
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return []
        entries: list[HistoryEntry] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            entries.append(
                HistoryEntry(
                    title=str(item.get("title") or "未命名"),
                    url=str(item.get("url") or ""),
                    filepath=str(item.get("filepath") or ""),
                    media_type=str(item.get("media_type") or "video"),
                    timestamp=str(item.get("timestamp") or ""),
                )
            )
        return entries[:MAX_HISTORY_ITEMS]
    except Exception:
        return []


def append_history(entry: HistoryEntry, path: Path | None = None) -> list[HistoryEntry]:
    target = path or get_history_path()
    entries = load_history(target)
    entries.insert(0, entry)
    entries = entries[:MAX_HISTORY_ITEMS]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps([asdict(e) for e in entries], ensure_ascii=False, indent=2), encoding="utf-8")
    return entries


def clear_history(path: Path | None = None) -> None:
    target = path or get_history_path()
    if target.exists():
        target.unlink()
