"""Build a slim, standalone MediaVault macOS .pkg installer (auto-installs to /Applications)."""

from __future__ import annotations

import os
import platform
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

import imageio_ffmpeg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from video_downloader import __version__

APP_NAME = "MediaVault"
VERSION = __version__
ARCH = platform.machine() or "arm64"
BUNDLE_ID = "com.local.mediavault"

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


def _trim_app_bundle(app_path: Path) -> None:
    """Remove unused translations, tests, and non-essential Qt plugins to slim down the bundle."""
    frameworks = app_path / "Contents" / "Frameworks"
    if not frameworks.exists():
        return

    # 1. Keep only Chinese Qt translations.
    translations_dir = frameworks / "PySide6" / "Qt" / "translations"
    if translations_dir.exists():
        for qm in translations_dir.glob("*.qm"):
            if "zh_CN" not in qm.name:
                qm.unlink(missing_ok=True)

    # 2. Remove bundled test directories.
    for rel in ("certifi/tests", "PySide6/Qt/qml"):
        target = frameworks / rel
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)

    # 3. Remove unused Qt plugin subfolders.
    plugins_dir = frameworks / "PySide6" / "Qt" / "plugins"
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

    # Re-apply ad-hoc signature after trimming files inside the bundle.
    subprocess.run(
        ["codesign", "--force", "--deep", "--sign", "-", str(app_path)],
        check=True,
    )


def create_pkg(app_path: Path, pkg_path: Path, build_dir: Path) -> None:
    """Package a .app bundle into a non-relocatable macOS .pkg targeting /Applications."""
    pkg_root = build_dir / "pkg_root"
    if pkg_root.exists():
        shutil.rmtree(pkg_root)
    pkg_root.mkdir(parents=True, exist_ok=True)

    staged_app = pkg_root / app_path.name
    shutil.copytree(app_path, staged_app, symlinks=True)

    comp_plist = build_dir / "components.plist"
    subprocess.run(
        ["pkgbuild", "--analyze", "--root", str(pkg_root), str(comp_plist)],
        check=True,
    )
    with comp_plist.open("rb") as fh:
        components = plistlib.load(fh)
    for comp in components:
        comp["BundleIsRelocatable"] = False
    with comp_plist.open("wb") as fh:
        plistlib.dump(components, fh)

    if pkg_path.exists():
        pkg_path.unlink()

    subprocess.run(
        [
            "pkgbuild",
            "--root",
            str(pkg_root),
            "--component-plist",
            str(comp_plist),
            "--identifier",
            BUNDLE_ID,
            "--version",
            VERSION,
            "--install-location",
            "/Applications",
            str(pkg_path),
        ],
        check=True,
    )


def main() -> int:
    project_root = Path(__file__).resolve().parent.parent
    entry_script = project_root / "src" / "video_downloader" / "main.py"
    ui_dir = project_root / "src" / "video_downloader" / "ui"
    chevron_svg = ui_dir / "chevron_down.svg"
    app_icon_png = ui_dir / "app_icon.png"
    app_icon_icns = ui_dir / "MediaVault.icns"
    ffmpeg_src = Path(imageio_ffmpeg.get_ffmpeg_exe())

    build_dir = project_root / "build"
    dist_dir = project_root / "dist"
    build_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_staged = build_dir / "ffmpeg"
    shutil.copy2(ffmpeg_src, ffmpeg_staged)
    ffmpeg_staged.chmod(0o755)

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
        "--icon",
        str(app_icon_icns),
        "--osx-bundle-identifier",
        BUNDLE_ID,
        "--paths",
        str(project_root / "src"),
        "--add-binary",
        f"{ffmpeg_staged}:.",
        "--add-data",
        f"{chevron_svg}:video_downloader/ui",
        "--add-data",
        f"{app_icon_png}:video_downloader/ui",
        "--collect-submodules",
        "yt_dlp",
        "--collect-all",
        "curl_cffi",
        "--collect-all",
        "certifi",
    ]
    for mod in _EXCLUDED_MODULES:
        cmd.extend(["--exclude-module", mod])
    cmd.append(str(entry_script))

    env = os.environ.copy()
    pyi_cache = build_dir / "pyinstaller_cache"
    pyi_cache.mkdir(parents=True, exist_ok=True)
    env["PYINSTALLER_CONFIG_DIR"] = str(pyi_cache)

    print("Running PyInstaller (slim profile)...")
    subprocess.run(cmd, cwd=project_root, env=env, check=True)

    app_path = dist_dir / f"{APP_NAME}.app"
    print("Trimming unused Qt translations and plugins...")
    _trim_app_bundle(app_path)

    pkg_path = dist_dir / f"{APP_NAME}-{VERSION}-{ARCH}.pkg"
    print("Creating macOS .pkg installer...")
    create_pkg(app_path, pkg_path, build_dir)

    shutil.rmtree(build_dir, ignore_errors=True)
    shutil.rmtree(dist_dir / APP_NAME, ignore_errors=True)
    shutil.rmtree(app_path, ignore_errors=True)
    spec_file = project_root / f"{APP_NAME}.spec"
    if spec_file.exists():
        spec_file.unlink()

    print(f"\nSlim installer ready: {pkg_path} ({pkg_path.stat().st_size / 1024 / 1024:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
