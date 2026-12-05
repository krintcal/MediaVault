"""Generate macOS .icns and PNG app icons from app_icon.svg using PySide6."""

from __future__ import annotations

import struct
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer


def render_svg_to_png_bytes(svg_path: Path, size: int) -> bytes:
    renderer = QSvgRenderer(str(svg_path))
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()

    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buf, "PNG")
    return bytes(buf.data())


def write_icns(icns_path: Path, png_by_type: list[tuple[bytes, bytes]]) -> None:
    """Write a standard macOS .icns file containing PNG icon chunks."""
    chunks = []
    for os_type, png_data in png_by_type:
        chunks.append(os_type + struct.pack(">I", len(png_data) + 8) + png_data)
    body = b"".join(chunks)
    header = b"icns" + struct.pack(">I", len(body) + 8)
    icns_path.write_bytes(header + body)


def generate_icons(project_root: Path) -> Path:
    svg_path = project_root / "src" / "video_downloader" / "ui" / "app_icon.svg"
    png_preview = project_root / "src" / "video_downloader" / "ui" / "app_icon.png"
    icns_path = project_root / "src" / "video_downloader" / "ui" / "MediaVault.icns"

    app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    _ = app

    png_256 = render_svg_to_png_bytes(svg_path, 256)
    png_preview.write_bytes(png_256)

    # Standard modern macOS PNG-backed ICNS icon types
    icns_specs = [
        (b"icp4", 16),
        (b"icp5", 32),
        (b"icp6", 64),
        (b"ic07", 128),
        (b"ic08", 256),
        (b"ic09", 512),
        (b"ic10", 1024),
    ]
    chunks = [(os_type, render_svg_to_png_bytes(svg_path, size)) for os_type, size in icns_specs]
    write_icns(icns_path, chunks)
    return icns_path


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    out = generate_icons(root)
    print("Generated icon:", out, out.stat().st_size, "bytes")
