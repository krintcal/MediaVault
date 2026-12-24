"""Vector SVG icon helpers rendered cleanly to QIcon / QPixmap for any theme color."""

from __future__ import annotations

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_ICON_SVGS: dict[str, str] = {
    "video": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
      <rect x="2.5" y="4.5" width="19" height="15" rx="3.5"/>
      <polygon points="10,9 15.5,12 10,15" fill="{color}" stroke="none"/>
    </svg>""",
    "image": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
      <rect x="3" y="4" width="18" height="16" rx="3.5"/>
      <circle cx="8.5" cy="9.5" r="1.6" fill="{color}" stroke="none"/>
      <path d="M21 15.5l-4.5-4.5-6 6-2.5-2.5L3 19"/>
    </svg>""",
    "history": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
      <path d="M12 4v11"/>
      <path d="M7.5 11.5L12 16l4.5-4.5"/>
      <path d="M4 17.5v1a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-1"/>
    </svg>""",
    "settings": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
      <circle cx="12" cy="12" r="3"/>
      <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.08a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.08a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>
    </svg>""",
    "empty_gallery": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 96" fill="none">
      <rect x="12" y="16" width="68" height="52" rx="12" fill="{accent}" fill-opacity="0.12" stroke="{accent}" stroke-opacity="0.45" stroke-width="2.2"/>
      <rect x="38" y="28" width="68" height="52" rx="12" fill="{card}" stroke="{accent}" stroke-width="2.4"/>
      <circle cx="58" cy="46" r="6" fill="{accent}" fill-opacity="0.75"/>
      <path d="M44 72L62 54L74 66L84 56L100 72" stroke="{accent}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>""",
    "empty_history": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 96" fill="none">
      <rect x="20" y="18" width="80" height="58" rx="12" fill="{accent}" fill-opacity="0.10" stroke="{accent}" stroke-width="2.4"/>
      <path d="M60 31v22" stroke="{accent}" stroke-width="2.8" stroke-linecap="round"/>
      <path d="M51 45l9 9 9-9" stroke="{accent}" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"/>
      <path d="M42 62h36" stroke="{accent}" stroke-opacity="0.55" stroke-width="2.6" stroke-linecap="round"/>
    </svg>""",
    "empty_video": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 96" fill="none">
      <rect x="16" y="16" width="88" height="58" rx="14" fill="{accent}" fill-opacity="0.10" stroke="{accent}" stroke-width="2.4"/>
      <path d="M51 34C51 31.8 53.4 30.4 55.3 31.5L73.5 42.5C75.3 43.6 75.3 46.4 73.5 47.5L55.3 58.5C53.4 59.6 51 58.2 51 56V34Z" fill="{accent}"/>
      <path d="M40 82H80" stroke="{accent}" stroke-opacity="0.55" stroke-width="3" stroke-linecap="round"/>
    </svg>""",
}


def render_svg_pixmap(name: str, size: int, color: str = "#64748b", accent: str = "#3b82f6", card: str = "#ffffff") -> QPixmap:
    svg_template = _ICON_SVGS[name]
    svg_str = svg_template.format(color=color, accent=accent, card=card)
    renderer = QSvgRenderer(QByteArray(svg_str.encode("utf-8")))
    w = size if not name.startswith("empty_") else int(size * 1.25)
    h = size
    img = QImage(w * 2, h * 2, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter, QRectF(0, 0, w * 2, h * 2))
    painter.end()
    pix = QPixmap.fromImage(img)
    pix.setDevicePixelRatio(2.0)
    return pix


def render_svg_icon(name: str, size: int = 18, color: str = "#64748b") -> QIcon:
    return QIcon(render_svg_pixmap(name, size=size, color=color))
