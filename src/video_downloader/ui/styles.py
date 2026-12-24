"""Three stylized art themes (Obsidian Studio, Frosted Studio, Warm Film) for MediaVault.

Design tokens follow strict single-accent discipline, WCAG AA contrast across light/dark modes,
and a locked 3-tier corner-radius scale (12px containers, 8px interactive controls, 6px pills).
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ThemePalette:
    key: str
    display_name: str
    is_dark: bool
    bg: str
    sidebar_bg: str
    card_bg: str
    card_border: str
    input_bg: str
    input_border: str
    text_primary: str
    text_secondary: str
    text_muted: str
    accent: str
    accent_hover: str
    accent_pressed: str
    accent_soft: str
    accent_border: str
    danger: str
    danger_bg: str
    danger_border: str
    pill_bg: str
    pill_border: str
    ok_bg: str
    ok_text: str
    ok_border: str
    warn_bg: str
    warn_text: str
    warn_border: str
    progress_track: str
    pressed_bg: str


THEMES: dict[str, ThemePalette] = {
    "obsidian": ThemePalette(
        key="obsidian",
        display_name="暗夜流光",
        is_dark=True,
        bg="#0b101b",
        sidebar_bg="#0f172a",
        card_bg="#141e33",
        card_border="#22314f",
        input_bg="#0e1627",
        input_border="#293a5c",
        text_primary="#f1f5f9",
        text_secondary="#cbd5e1",
        text_muted="#7c90b0",
        accent="#0ea5e9",
        accent_hover="#38bdf8",
        accent_pressed="#0284c7",
        accent_soft="rgba(14, 165, 233, 0.14)",
        accent_border="rgba(14, 165, 233, 0.42)",
        danger="#f87171",
        danger_bg="rgba(248, 113, 113, 0.14)",
        danger_border="rgba(248, 113, 113, 0.40)",
        pill_bg="#1b2844",
        pill_border="#2a3d63",
        ok_bg="rgba(16, 185, 129, 0.14)",
        ok_text="#34d399",
        ok_border="rgba(52, 211, 153, 0.35)",
        warn_bg="rgba(245, 158, 11, 0.14)",
        warn_text="#fbbf24",
        warn_border="rgba(251, 191, 36, 0.35)",
        progress_track="#1e2d4a",
        pressed_bg="#233456",
    ),
    "frosted": ThemePalette(
        key="frosted",
        display_name="苹果极简",
        is_dark=False,
        bg="#f2f5fa",
        sidebar_bg="#ffffff",
        card_bg="#ffffff",
        card_border="#e2e8f0",
        input_bg="#ffffff",
        input_border="#cbd5e1",
        text_primary="#0f172a",
        text_secondary="#334155",
        text_muted="#64748b",
        accent="#007aff",
        accent_hover="#0066d6",
        accent_pressed="#0055b3",
        accent_soft="#eff6ff",
        accent_border="#bfdbfe",
        danger="#dc2626",
        danger_bg="#fef2f2",
        danger_border="#fca5a5",
        pill_bg="#f1f5f9",
        pill_border="#e2e8f0",
        ok_bg="#ecfdf5",
        ok_text="#047857",
        ok_border="#a7f3d0",
        warn_bg="#fffbeb",
        warn_text="#b45309",
        warn_border="#fde68a",
        progress_track="#e2e8f0",
        pressed_bg="#e2e8f0",
    ),
    "warm_film": ThemePalette(
        key="warm_film",
        display_name="暖纸胶片",
        is_dark=False,
        bg="#f7f2ea",
        sidebar_bg="#fdfaf5",
        card_bg="#fffdf9",
        card_border="#e5d9c8",
        input_bg="#ffffff",
        input_border="#d8c9b4",
        text_primary="#1c1917",
        text_secondary="#44403c",
        text_muted="#78716c",
        accent="#c2410c",
        accent_hover="#9a3412",
        accent_pressed="#7c2d12",
        accent_soft="#fff7ed",
        accent_border="#fdba74",
        danger="#b91c1c",
        danger_bg="#fef2f2",
        danger_border="#fca5a5",
        pill_bg="#f3ece1",
        pill_border="#e5d9c8",
        ok_bg="#ecfdf5",
        ok_text="#047857",
        ok_border="#a7f3d0",
        warn_bg="#fef3c7",
        warn_text="#92400e",
        warn_border="#fcd34d",
        progress_track="#e7ddd0",
        pressed_bg="#e8dfd2",
    ),
}


def get_theme(key: str) -> ThemePalette:
    return THEMES.get(key, THEMES["obsidian"])


def resolve_ui_asset(filename: str) -> Path:
    """Resolve a UI asset path in both development and PyInstaller frozen modes."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "video_downloader" / "ui" / filename
        if candidate.exists():
            return candidate
    return Path(__file__).resolve().parent / filename


def build_app_stylesheet(theme_key: str = "obsidian") -> str:
    """Build the complete MediaVault QSS for the chosen art theme."""
    t = get_theme(theme_key)
    chevron_path = resolve_ui_asset("chevron_down.svg").as_posix()
    return f"""
QMainWindow, QDialog {{
    background-color: {t.bg};
}}

QWidget {{
    font-family: -apple-system, "PingFang SC", "Microsoft YaHei", "Segoe UI", sans-serif;
    font-size: 13px;
    color: {t.text_primary};
}}

/* --- Tier 1: Containers (12px radius) --- */
QFrame#sidebar {{
    background-color: {t.sidebar_bg};
    border: 1px solid {t.card_border};
    border-radius: 12px;
}}

QFrame#card {{
    background-color: {t.card_bg};
    border: 1px solid {t.card_border};
    border-radius: 12px;
}}

QFrame#heroBar {{
    background-color: {t.card_bg};
    border: 1px solid {t.card_border};
    border-radius: 12px;
}}

QFrame#divider {{
    background-color: {t.card_border};
    max-height: 1px;
    min-height: 1px;
}}

QFrame#footerBar {{
    background-color: transparent;
    border: none;
    border-top: 1px solid {t.card_border};
    border-radius: 0px;
}}

/* --- Tier 2: Interactive Controls (8px radius) --- */
QPushButton#sidebarNav {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 0 12px;
    text-align: left;
    color: {t.text_secondary};
    font-weight: 500;
}}

QPushButton#sidebarNav:hover {{
    background-color: {t.pill_bg};
    color: {t.text_primary};
}}

QPushButton#sidebarNav:pressed {{
    background-color: {t.pressed_bg};
}}

QPushButton#sidebarNav:checked {{
    background-color: {t.accent_soft};
    border: 1px solid {t.accent_border};
    color: {t.accent};
    font-weight: 600;
}}

/* --- Tier 3: Chips & Pills (6px radius) --- */
QPushButton#themeChip {{
    background-color: {t.pill_bg};
    border: 1px solid {t.pill_border};
    border-radius: 6px;
    padding: 0 10px;
    font-size: 12px;
    font-weight: 600;
    color: {t.text_secondary};
}}

QPushButton#themeChip:hover {{
    border-color: {t.accent_border};
    color: {t.text_primary};
}}

QPushButton#themeChip:pressed {{
    background-color: {t.pressed_bg};
}}

QPushButton#themeChip:checked {{
    background-color: {t.accent_soft};
    border: 1px solid {t.accent};
    color: {t.accent};
}}

QLabel#appTitle {{
    font-size: 18px;
    font-weight: 700;
    color: {t.text_primary};
}}

QLabel#pageTitle {{
    font-size: 18px;
    font-weight: 700;
    color: {t.text_primary};
}}

QLabel#versionPill {{
    background-color: {t.accent_soft};
    color: {t.accent};
    border: 1px solid {t.accent_border};
    border-radius: 6px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 600;
}}

QLabel#subtitle {{
    font-size: 12px;
    color: {t.text_muted};
}}

QLabel#sectionTitle {{
    font-size: 13px;
    font-weight: 600;
    color: {t.text_secondary};
}}

QLabel#videoTitle {{
    font-size: 15px;
    font-weight: 700;
    color: {t.text_primary};
}}

QLabel#metaText {{
    font-size: 12px;
    color: {t.text_muted};
}}

QLabel#errorText {{
    font-size: 12px;
    color: {t.danger};
    font-weight: 500;
}}

QLabel#badgePill {{
    background-color: {t.pill_bg};
    color: {t.text_secondary};
    border: 1px solid {t.pill_border};
    border-radius: 6px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 500;
}}

QLabel#statusOkPill {{
    background-color: {t.ok_bg};
    color: {t.ok_text};
    border: 1px solid {t.ok_border};
    border-radius: 6px;
    padding: 3px 9px;
    font-size: 12px;
    font-weight: 600;
}}

QLabel#statusWarnPill {{
    background-color: {t.warn_bg};
    color: {t.warn_text};
    border: 1px solid {t.warn_border};
    border-radius: 6px;
    padding: 3px 9px;
    font-size: 12px;
    font-weight: 600;
}}

QLabel#statusErrorPill {{
    background-color: {t.danger_bg};
    color: {t.danger};
    border: 1px solid {t.danger_border};
    border-radius: 6px;
    padding: 3px 9px;
    font-size: 12px;
    font-weight: 600;
}}

QLabel#thumbnailBox {{
    background-color: {t.input_bg};
    border: 1px solid {t.card_border};
    border-radius: 8px;
    color: {t.text_muted};
}}

QLineEdit {{
    background-color: {t.input_bg};
    border: 1px solid {t.input_border};
    border-radius: 8px;
    padding: 0 11px;
    color: {t.text_primary};
    selection-background-color: {t.accent};
    selection-color: #ffffff;
}}

QLineEdit:focus {{
    border: 1px solid {t.accent};
}}

QLineEdit:disabled {{
    color: {t.text_muted};
}}

QComboBox {{
    background-color: {t.input_bg};
    border: 1px solid {t.input_border};
    border-radius: 8px;
    padding: 0 30px 0 11px;
    color: {t.text_primary};
}}

QComboBox:focus {{
    border: 1px solid {t.accent};
}}

QComboBox:disabled {{
    color: {t.text_muted};
}}

QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 28px;
    border: none;
    background: transparent;
}}

QComboBox::down-arrow {{
    image: url("{chevron_path}");
    width: 12px;
    height: 12px;
}}

QComboBox QAbstractItemView {{
    background-color: {t.card_bg};
    border: 1px solid {t.input_border};
    border-radius: 8px;
    color: {t.text_primary};
    selection-background-color: {t.accent_soft};
    selection-color: {t.accent};
    padding: 4px;
    outline: 0;
}}

QComboBox QAbstractItemView::item {{
    min-height: 30px;
    padding: 4px 10px;
    border-radius: 6px;
    border: none;
    background-color: transparent;
}}

QComboBox QAbstractItemView::item:hover,
QComboBox QAbstractItemView::item:selected {{
    background-color: {t.accent_soft};
    color: {t.accent};
    border: none;
}}

QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 4px 2px 4px 2px;
}}

QScrollBar::handle:vertical {{
    background: {t.input_border};
    min-height: 28px;
    border-radius: 4px;
}}

QScrollBar::handle:vertical:hover {{
    background: {t.text_muted};
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
    height: 0px;
}}

QPushButton {{
    background-color: {t.input_bg};
    border: 1px solid {t.input_border};
    border-radius: 8px;
    padding: 0 14px;
    font-weight: 500;
    color: {t.text_primary};
}}

QPushButton:hover {{
    background-color: {t.pill_bg};
    border-color: {t.accent_border};
}}

QPushButton:pressed {{
    background-color: {t.pressed_bg};
}}

QPushButton:disabled {{
    color: {t.text_muted};
    border-color: {t.card_border};
}}

QPushButton#primaryButton {{
    background-color: {t.accent};
    border: none;
    color: #ffffff;
    font-weight: 600;
}}

QPushButton#primaryButton:hover {{
    background-color: {t.accent_hover};
}}

QPushButton#primaryButton:pressed {{
    background-color: {t.accent_pressed};
}}

QPushButton#primaryButton:disabled {{
    background-color: {t.pill_border};
    color: {t.text_muted};
}}

QPushButton#dangerButton {{
    background-color: transparent;
    border: 1px solid {t.danger_border};
    color: {t.danger};
}}

QPushButton#dangerButton:hover {{
    background-color: {t.danger_bg};
}}

QPushButton#dangerButton:pressed {{
    background-color: {t.danger_bg};
    border-color: {t.danger};
}}

QPushButton#dangerButton:disabled {{
    border-color: {t.card_border};
    color: {t.text_muted};
}}

QPushButton#ghostButton {{
    background-color: transparent;
    border: none;
    color: {t.text_muted};
    padding: 0 6px;
    font-size: 12px;
}}

QPushButton#ghostButton:hover {{
    color: {t.accent};
}}

QPushButton#ghostButton:pressed {{
    color: {t.accent_pressed};
}}

QFrame#stepperBox {{
    background-color: {t.input_bg};
    border: 1px solid {t.input_border};
    border-radius: 8px;
}}

QPushButton#stepperBtn {{
    background-color: transparent;
    border: none;
    border-radius: 6px;
    font-size: 16px;
    font-weight: 700;
    color: {t.text_secondary};
    padding: 0;
}}

QPushButton#stepperBtn:hover {{
    background-color: {t.accent_soft};
    color: {t.accent};
}}

QPushButton#stepperBtn:pressed {{
    background-color: {t.pressed_bg};
}}

QLabel#stepperValue {{
    font-size: 13px;
    font-weight: 600;
    color: {t.text_primary};
}}

QProgressBar {{
    background-color: {t.progress_track};
    border: none;
    border-radius: 4px;
    height: 8px;
    text-align: center;
}}

QProgressBar::chunk {{
    background-color: {t.accent};
    border-radius: 4px;
}}

QPlainTextEdit {{
    background-color: {t.input_bg};
    border: 1px solid {t.card_border};
    border-radius: 8px;
    padding: 8px 10px;
    font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace;
    font-size: 12px;
    color: {t.text_secondary};
}}

QListWidget#imageGallery {{
    background-color: {t.input_bg};
    border: 1px solid {t.card_border};
    border-radius: 12px;
    padding: 8px;
    outline: 0;
}}

QListWidget#imageGallery::item {{
    background-color: {t.card_bg};
    border: 1px solid {t.card_border};
    border-radius: 8px;
    padding: 6px;
    margin: 4px;
    color: {t.text_primary};
}}

QListWidget#imageGallery::item:selected {{
    border: 1px solid {t.accent};
    background-color: {t.accent_soft};
    color: {t.accent};
}}
"""


APP_STYLESHEET = build_app_stylesheet("obsidian")
