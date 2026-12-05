# MediaVault

基于 **Python + PySide6 + yt-dlp + ffmpeg + curl_cffi + 轻量 CDP** 的 macOS 全能网页媒体抓取桌面应用（视频 / 音频 / 图片）。

## 核心特性

- **视频与音频抓取**：支持 B站、YouTube、主流公开视频站、网盘分享页与直链流，支持 MP4 / MKV / WebM 无损合流及 MP3 (320kbps) / M4A 音频提取。
- **三层高适配引擎**：`yt-dlp` 原生解析 → `curl_cffi` TLS 兼容传输层重试 → 静态 HTML / `iframe` + 本机 Chrome 轻量 CDP 动态嗅探 + 直链流式下载兜底。
- **网页图片嗅探与批量保存**：支持 `srcset` 高清原图、懒加载与多屏滚动嗅探，提供缩略图画廊、按格式/尺寸筛选、双击大图预览与多线程批量保存。
- **实时下载列表**：统一管理排队中、下载中、已完成与失败任务，支持独立进度条、明确失败原因展示、一键重试与在 Finder 中定位。
- **3 套风格化美术主题**：内置 **暗夜流光 (Obsidian)**、**苹果极简 (Frosted)** 与 **暖纸胶片 (Warm Film)**，可在设置页一键切换。
- **轻量高性能**：`yt-dlp` 按需懒加载、80ms 进度节流、HTTP/2 连接池复用，macOS `.pkg` 精简安装包约 90 MB（内置 `ffmpeg`）。

## 开发运行

```bash
uv sync --python 3.12
uv run video-downloader
```

## 运行测试

```bash
uv run pytest
```

## 打包 macOS `.pkg` 安装包

```bash
uv run python scripts/build_macos_app.py
```

产物将生成在 `dist/MediaVault-<version>-arm64.pkg`，双击即可自动安装并覆盖 `/Applications/MediaVault.app`。
