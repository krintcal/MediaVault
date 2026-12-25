"""Build a slim, standalone MediaVault Windows installer (PyInstaller + Inno Setup / portable ZIP)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import imageio_ffmpeg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from video_downloader import __version__

APP_NAME = "MediaVault"
VERSION = __version__

_EXCLUDED_MODULES = [
    "playwright",
    "pytest",
    "tkinter",
    "unittest",
    "pydoc",
    "doctest",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtPdf",
    "PySide6.QtQuick",
    "PySide6.QtQml",
    "PySide6.Qt3DCore",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtSql",
    "PySide6.QtBluetooth",
    "PySide6.QtCharts",
    "PySide6.QtPositioning",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSpatialAudio",
    "PySide6.QtTest",
    "PySide6.QtTextToSpeech",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtPrintSupport",
    "PySide6.QtLocation",
    "PySide6.QtNfc",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtStateMachine",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
    "PySide6.QtGraphs",
    "PySide6.QtDataVisualization",
    "PySide6.QtVirtualKeyboard",
]


def _trim_dist_folder(app_dir: Path) -> None:
    """Remove unused Qt translations, QML, and non-essential plugins to keep Windows package slim."""
    internal = app_dir / "_internal"
    if not internal.exists():
        return

    translations_dir = internal / "PySide6" / "translations"
    if translations_dir.exists():
        for qm in translations_dir.glob("*.qm"):
            if "zh_CN" not in qm.name:
                qm.unlink(missing_ok=True)

    for rel in ("certifi/tests", "PySide6/qml"):
        target = internal / rel
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)

    plugins_dir = internal / "PySide6" / "plugins"
    if plugins_dir.exists():
        for unused in (
            "sqldrivers",
            "multimedia",
            "position",
            "sensors",
            "geoservices",
            "texttospeech",
            "webview",
            "canbus",
            "sceneparsers",
            "renderers",
            "assetimporters",
            "geometryloaders",
        ):
            p = plugins_dir / unused
            if p.exists():
                shutil.rmtree(p, ignore_errors=True)


def _ensure_windows_ico(png_path: Path, ico_path: Path) -> Path | None:
    """Convert app_icon.png to a Windows .ico using PySide6 (zero extra dependencies)."""
    if not png_path.exists():
        return None
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QImage

        img = QImage(str(png_path))
        if img.isNull():
            return None
        scaled = img.scaled(256, 256, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        if scaled.save(str(ico_path), "ICO"):
            return ico_path
    except Exception:
        return None
    return None


def _build_inno_setup(app_dir: Path, dist_dir: Path, build_dir: Path, ico_path: Path | None) -> Path | None:
    iscc = shutil.which("iscc") or shutil.which("ISCC")
    if not iscc:
        for candidate in (
            Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
            Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
        ):
            if candidate.exists():
                iscc = str(candidate)
                break
    if not iscc:
        return None

    iss_path = build_dir / "MediaVault.iss"
    icon_line = f'SetupIconFile={ico_path}' if (ico_path and ico_path.exists()) else ""
    iss_content = f"""
[Setup]
AppName={APP_NAME}
AppVersion={VERSION}
AppPublisher=krintcal
DefaultDirName={{autopf}}\\{APP_NAME}
DefaultGroupName={APP_NAME}
OutputDir={dist_dir}
OutputBaseFilename={APP_NAME}-{VERSION}-win64-setup
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
{icon_line}

[Files]
Source: "{app_dir}\\*"; DestDir: "{{app}}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{{group}}\\{APP_NAME}"; Filename: "{{app}}\\{APP_NAME}.exe"
Name: "{{autodesktop}}\\{APP_NAME}"; Filename: "{{app}}\\{APP_NAME}.exe"

[Run]
Filename: "{{app}}\\{APP_NAME}.exe"; Description: "启动 {APP_NAME}"; Flags: nowait postinstall skipifsilent
""".strip()
    iss_path.write_text(iss_content, encoding="utf-8")
    subprocess.run([iscc, str(iss_path)], check=True)
    expected = dist_dir / f"{APP_NAME}-{VERSION}-win64-setup.exe"
    return expected if expected.exists() else None


def _create_portable_zip(app_dir: Path, zip_path: Path) -> Path:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in app_dir.rglob("*"):
            if file_path.is_file():
                zf.write(file_path, arcname=f"{APP_NAME}/{file_path.relative_to(app_dir)}")
    return zip_path


def main() -> int:
    project_root = Path(__file__).resolve().parent.parent
    dist_dir = project_root / "dist"
    build_dir = project_root / "build"
    cache_dir = build_dir / "pyinstaller_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    app_dir = dist_dir / APP_NAME
    if app_dir.exists():
        shutil.rmtree(app_dir)

    ui_dir = project_root / "src" / "video_downloader" / "ui"
    icon_png = ui_dir / "app_icon.png"
    chevron_svg = ui_dir / "chevron_down.svg"
    ico_path = _ensure_windows_ico(icon_png, build_dir / "MediaVault.ico")
    ffmpeg_bin = Path(imageio_ffmpeg.get_ffmpeg_exe())
    sep = ";" if sys.platform == "win32" else ":"

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--onedir",
        "--name",
        APP_NAME,
        "--paths",
        str(project_root / "src"),
        "--add-binary",
        f"{ffmpeg_bin}{sep}bin",
        "--add-data",
        f"{icon_png}{sep}video_downloader/ui",
        "--add-data",
        f"{chevron_svg}{sep}video_downloader/ui",
        "--hidden-import",
        "curl_cffi",
        "--hidden-import",
        "curl_cffi.requests",
        "--hidden-import",
        "websockets",
        "--hidden-import",
        "websockets.sync.client",
        "--collect-submodules",
        "yt_dlp",
        "--collect-data",
        "curl_cffi",
    ]
    if ico_path and ico_path.exists():
        cmd.extend(["--icon", str(ico_path)])
    for mod in _EXCLUDED_MODULES:
        cmd.extend(["--exclude-module", mod])
    cmd.append(str(project_root / "src" / "video_downloader" / "main.py"))

    env = os.environ.copy()
    env["PYINSTALLER_CONFIG_DIR"] = str(cache_dir)

    print("Running PyInstaller (Windows slim profile)...")
    subprocess.run(cmd, cwd=project_root, env=env, check=True)

    print("Trimming unused Qt translations and plugins...")
    _trim_dist_folder(app_dir)

    setup_exe = _build_inno_setup(app_dir, dist_dir, build_dir, ico_path)
    if setup_exe is not None:
        size_mb = setup_exe.stat().st_size / (1024 * 1024)
        print(f"\nWindows installer ready: {setup_exe} ({size_mb:.1f} MB)")
    else:
        zip_path = _create_portable_zip(app_dir, dist_dir / f"{APP_NAME}-{VERSION}-win64-portable.zip")
        size_mb = zip_path.stat().st_size / (1024 * 1024)
        print(f"\nInno Setup not found; portable ZIP ready: {zip_path} ({size_mb:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
