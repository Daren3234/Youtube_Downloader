from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from urllib.parse import parse_qs, urlparse

try:
    from yt_dlp import YoutubeDL
except ImportError:
    YoutubeDL = None


APP_TITLE = "YouTube 下载器"
DEFAULT_DOWNLOAD_DIR = Path.home() / "Downloads"
CONFIG_DIR = Path(os.environ.get("APPDATA", Path.home() / ".config")) / "YouTubeDownloader"
CONFIG_FILE = CONFIG_DIR / "settings.json"
HISTORY_FILE = CONFIG_DIR / "download_history.json"
MAX_HISTORY_ITEMS = 500


ERROR_HELP = {
    "网络连接错误": "请检查网络、DNS 或代理设置，然后重试。",
    "请求过于频繁（HTTP 429）": "YouTube 暂时限制了请求。请暂停一段时间后再试，避免连续大量下载。",
    "访问被拒绝（HTTP 403）": "可能遇到反爬虫验证、访问限制或请求被拒绝。稍后重试，并确认 yt-dlp 已更新。",
    "需要登录或年龄验证": "该内容可能需要登录、年龄验证或有效的浏览器 Cookies。",
    "地区限制": "该视频可能不允许在当前地区播放。",
    "视频不存在或不可用": "视频可能已删除、设为私人、被限制，或当前账号没有观看权限。",
    "画质或格式不可用": "该视频没有提供所要求的格式。可尝试其他格式，或使用较低画质。",
    "FFmpeg 缺失或无法运行": "请确认 FFmpeg 和 FFprobe 已正确安装，或已放入 EXE 同目录 / assets 目录。",
    "JavaScript 运行环境问题": "请确认打包中包含 Deno，并且 yt-dlp-ejs 已安装；然后更新 yt-dlp。",
    "保存位置或磁盘空间错误": "请检查文件夹权限、磁盘剩余空间，以及保存路径是否仍然存在。",
    "不支持的链接": "请使用 YouTube 视频、Shorts、直播回放或播放列表网址。",
    "其他下载错误": "请查看下方错误详情。更新 yt-dlp 后再试，或将错误内容提供给支持人员。",
}


def classify_error(message: str) -> str:
    """将 yt-dlp / FFmpeg 常见错误归类，方便用户判断问题原因。"""
    text = str(message or "").lower()

    if any(word in text for word in (
        "ffmpeg was not found", "ffmpeg not found", "ffprobe not found",
        "ffmpeg is not installed", "ffprobe is not installed", "unable to postprocess",
        "postprocessing: ffmpeg", "ffmpeg exited with code",
    )):
        return "FFmpeg 缺失或无法运行"
    if any(word in text for word in (
        "javascript", "deno", "yt-dlp-ejs", "js runtime", "challenge solving",
        "signature extraction failed", "nsig extraction failed",
    )):
        return "JavaScript 运行环境问题"
    if any(word in text for word in (
        "http error 429", "http 429", "too many requests", "rate limit",
    )):
        return "请求过于频繁（HTTP 429）"
    if any(word in text for word in (
        "http error 403", "http 403", "forbidden", "access denied",
    )):
        return "访问被拒绝（HTTP 403）"
    if any(word in text for word in (
        "geo-restricted", "not available in your country", "not available in your region",
        "geographic restriction", "blocked in your country",
    )):
        return "地区限制"
    if any(word in text for word in (
        "sign in to confirm", "login required", "log in to", "age-restricted",
        "age restricted", "confirm your age", "cookies are required", "members-only",
        "join this channel",
    )):
        return "需要登录或年龄验证"
    if any(word in text for word in (
        "private video", "video unavailable", "video has been removed", "has been removed",
        "this video is private", "this video is unavailable", "http error 404",
        "video not found", "deleted video",
    )):
        return "视频不存在或不可用"
    if any(word in text for word in (
        "requested format is not available", "no video formats found", "no formats found",
        "requested format not available", "format is not available",
    )):
        return "画质或格式不可用"
    if any(word in text for word in (
        "permission denied", "errno 13", "no space left", "disk is full",
        "not enough space", "read-only file system", "cannot write", "access to the path",
    )):
        return "保存位置或磁盘空间错误"
    if any(word in text for word in (
        "unsupported url", "unsupported url", "not a valid url", "invalid url",
        "unsupported site",
    )):
        return "不支持的链接"
    if any(word in text for word in (
        "timed out", "timeout", "connection reset", "connection refused",
        "temporary failure in name resolution", "getaddrinfo failed", "name or service not known",
        "network is unreachable", "unable to download webpage", "urlopen error",
        "ssl:", "tls", "certificate verify failed", "connection aborted",
    )):
        return "网络连接错误"
    return "其他下载错误"


def extract_video_id(url: str) -> str | None:
    """從 YouTube URL 擷取影片 ID（支援 watch、youtu.be、shorts、live、embed）。"""
    try:
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        if query.get("v"):
            return query["v"][0]

        host = (parsed.hostname or "").lower()
        if host == "youtu.be":
            return parsed.path.strip("/").split("/")[0] or None

        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) >= 2 and parts[0] in {"shorts", "live", "embed", "v"}:
            return parts[1]
    except (ValueError, IndexError):
        return None
    return None


def extract_playlist_id(url: str) -> str | None:
    try:
        values = parse_qs(urlparse(url).query).get("list")
        return values[0] if values else None
    except ValueError:
        return None


def parse_playlist_range(value: str, maximum: int | None = None) -> str:
    """接受 1-10,12,15-18，轉換為 yt-dlp 的 1:10,12,15:18 格式。"""
    raw = value.strip().replace(" ", "")
    if not raw:
        raise ValueError("請輸入播放列表範圍，例如：1-10,12,15-18。")

    converted: list[str] = []
    for part in raw.split(","):
        if not part:
            raise ValueError("範圍格式不正確，請使用例如 1-10,12,15-18。")
        match = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not match:
            raise ValueError(f"無法識別範圍項目：{part}。請使用例如 1-10,12,15-18。")
        start = int(match.group(1))
        end_text = match.group(2)
        end = int(end_text) if end_text else None
        if start < 1 or (end is not None and end < 1):
            raise ValueError("播放列表位置必须从 1 开始。")
        if end is not None and end < start:
            raise ValueError(f"范围 {part} 的结束位置不能小于开始位置。")
        if maximum and (start > maximum or (end is not None and end > maximum)):
            raise ValueError(f"范围 {part} 超出了播放列表总数（{maximum} 个）。")
        converted.append(f"{start}:{end}" if end is not None else str(start))
    return ",".join(converted)


class QueueLogger:
    """把 yt-dlp 的日志送回 GUI 线程，并收集错误信息。"""

    def __init__(self, message_queue: queue.Queue, errors: list[str] | None = None):
        self.message_queue = message_queue
        self.errors = errors if errors is not None else []

    def debug(self, message):
        pass

    def info(self, message):
        text = str(message or "")
        if "has already been downloaded" in text.lower() or "download archive" in text.lower():
            self.message_queue.put(("status", "检测到已下载项目，正在自动跳过重复文件……"))

    def warning(self, message):
        text = str(message or "").strip()
        if text:
            self.message_queue.put(("status", f"提示：{text[:220]}"))

    def error(self, message):
        text = str(message or "未知错误").strip()
        self.errors.append(text)
        self.message_queue.put(("item_error", classify_error(text), text[:350]))


class YouTubeDownloaderApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("930x730")
        self.root.minsize(860, 680)
        self.root.resizable(True, True)

        self.message_queue: queue.Queue = queue.Queue()
        self.url_var = tk.StringVar()
        self.format_var = tk.StringVar(value="mp4")
        self.scope_var = tk.StringVar(value="all")
        self.range_var = tk.StringVar(value="1-10")
        self.status_var = tk.StringVar(value="等待输入 YouTube 网址。")
        self.detect_var = tk.StringVar(value="尚未检测链接。点击「检测链接」识别视频或播放列表。")
        self.scope_hint_var = tk.StringVar(value="检测网址后，程序会显示可选的下载范围。")

        self.download_dir = self._load_download_dir()
        self.download_dir_var = tk.StringVar(value=f"保存位置：{self.download_dir}")

        self.detected_info: dict | None = None
        self.last_detected_url: str | None = None
        self.analysis_running = False
        self.download_running = False
        self.pending_download_after_analysis = False

        self._build_ui()
        self.url_var.trace_add("write", self._on_url_changed)
        self.scope_var.trace_add("write", lambda *_: self._update_scope_controls())
        self.root.after(150, self._process_queue)

    @staticmethod
    def _load_download_dir() -> Path:
        try:
            if CONFIG_FILE.is_file():
                settings = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                saved_path = settings.get("download_dir")
                if saved_path:
                    path = Path(saved_path).expanduser()
                    if path.exists() and path.is_dir():
                        return path
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            pass
        return DEFAULT_DOWNLOAD_DIR

    def _save_download_dir(self) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(
            json.dumps({"download_dir": str(self.download_dir)}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _load_history(self) -> list[dict]:
        try:
            if HISTORY_FILE.is_file():
                data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return [item for item in data if isinstance(item, dict)]
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            pass
        return []

    def _append_history(self, records: list[dict]) -> None:
        if not records:
            return
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        current = self._load_history()
        current = records + current
        HISTORY_FILE.write_text(
            json.dumps(current[:MAX_HISTORY_ITEMS], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _build_ui(self) -> None:
        main = ttk.Frame(self.root, padding=18)
        main.pack(fill="both", expand=True)

        ttk.Label(main, text="YouTube 视频下载器", font=("Segoe UI", 19, "bold")).pack(anchor="w")
        ttk.Label(
            main,
            text="支持单个视频、Shorts 和完整播放列表；可下载 MP3 或最高 1080p MP4。",
            font=("Segoe UI", 10),
        ).pack(anchor="w", pady=(4, 16))

        ttk.Label(main, text="YouTube 网址").pack(anchor="w")
        url_row = ttk.Frame(main)
        url_row.pack(fill="x", pady=(5, 8))
        self.url_entry = ttk.Entry(url_row, textvariable=self.url_var, font=("Segoe UI", 10))
        self.url_entry.pack(side="left", fill="x", expand=True, ipady=6)
        self.detect_button = ttk.Button(url_row, text="检测链接", width=12, command=self.detect_link)
        self.detect_button.pack(side="left", padx=(8, 0), ipady=3)
        self.clear_button = ttk.Button(url_row, text="清除", width=8, command=lambda: self.url_var.set(""))
        self.clear_button.pack(side="left", padx=(8, 0), ipady=3)
        self.url_entry.focus_set()

        ttk.Label(main, textvariable=self.detect_var, foreground="#245a85", wraplength=850).pack(
            anchor="w", fill="x", pady=(0, 10)
        )

        scope_frame = ttk.LabelFrame(main, text="下载范围", padding=10)
        scope_frame.pack(fill="x", pady=(0, 12))
        scope_row = ttk.Frame(scope_frame)
        scope_row.pack(fill="x")
        self.scope_all_radio = ttk.Radiobutton(
            scope_row, text="下载整个播放列表", variable=self.scope_var, value="all"
        )
        self.scope_all_radio.pack(side="left", padx=(0, 20))
        self.scope_current_radio = ttk.Radiobutton(
            scope_row, text="仅下载当前视频", variable=self.scope_var, value="current"
        )
        self.scope_current_radio.pack(side="left", padx=(0, 20))
        self.scope_range_radio = ttk.Radiobutton(
            scope_row, text="自定义范围", variable=self.scope_var, value="range"
        )
        self.scope_range_radio.pack(side="left")

        range_row = ttk.Frame(scope_frame)
        range_row.pack(fill="x", pady=(8, 0))
        ttk.Label(range_row, text="播放列表位置：").pack(side="left")
        self.range_entry = ttk.Entry(range_row, textvariable=self.range_var, width=22)
        self.range_entry.pack(side="left", padx=(4, 10))
        ttk.Label(range_row, text="例如 1-10,12,15-18（表示第 1 至 10、12、15 至 18 个）").pack(side="left")
        ttk.Label(scope_frame, textvariable=self.scope_hint_var, foreground="#666666").pack(
            anchor="w", pady=(6, 0)
        )

        format_frame = ttk.LabelFrame(main, text="下载格式", padding=10)
        format_frame.pack(fill="x", pady=(0, 12))
        ttk.Radiobutton(
            format_frame, text="MP4 视频（最高 1080p）", variable=self.format_var, value="mp4"
        ).pack(side="left", padx=(0, 28))
        ttk.Radiobutton(
            format_frame, text="MP3 音频（192 kbps）", variable=self.format_var, value="mp3"
        ).pack(side="left")

        self.download_dir_label = ttk.Label(
            main, textvariable=self.download_dir_var, foreground="#555555",
            wraplength=850, justify="left",
        )
        self.download_dir_label.pack(anchor="w", fill="x", pady=(0, 12))

        self.progress = ttk.Progressbar(main, mode="determinate", maximum=100)
        self.progress.pack(fill="x", pady=(0, 8))
        ttk.Label(main, textvariable=self.status_var, wraplength=850, justify="left").pack(
            anchor="w", fill="x", pady=(0, 14)
        )

        button_row = ttk.Frame(main)
        button_row.pack(anchor="w", fill="x")
        self.download_button = ttk.Button(
            button_row, text="开始下载", width=15, command=self.start_download
        )
        self.download_button.pack(side="left", ipady=5)
        self.open_folder_button = ttk.Button(
            button_row, text="打开下载文件夹", width=18, command=self.open_download_folder
        )
        self.open_folder_button.pack(side="left", padx=(9, 0), ipady=5)
        self.change_folder_button = ttk.Button(
            button_row, text="更改保存位置", width=16, command=self.change_download_folder
        )
        self.change_folder_button.pack(side="left", padx=(9, 0), ipady=5)
        self.history_button = ttk.Button(
            button_row, text="下载历史", width=12, command=self.show_download_history
        )
        self.history_button.pack(side="left", padx=(9, 0), ipady=5)

        ttk.Label(
            main,
            text=(
                "提示：播放列表会自动建立独立文件夹；下载记录会跳过已成功下载的项目。"
                "中断的 .part 文件可在下次下载时继续。"
            ),
            foreground="#666666", wraplength=850, justify="left",
        ).pack(anchor="w", pady=(16, 0))

        self._update_scope_controls()

    @staticmethod
    def _is_youtube_url(url: str) -> bool:
        try:
            parsed = urlparse(url)
            host = (parsed.hostname or "").lower()
            return parsed.scheme in ("http", "https") and (
                host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com")
            )
        except ValueError:
            return False

    def _on_url_changed(self, *_args) -> None:
        url = self.url_var.get().strip()
        if self.last_detected_url and url != self.last_detected_url:
            self.detected_info = None
            self.last_detected_url = None
            self.detect_var.set("网址已修改，请重新检测链接。")
            self._update_scope_controls()

    def _update_scope_controls(self) -> None:
        info = self.detected_info
        is_playlist = bool(info and info.get("is_playlist"))
        has_current = bool(info and info.get("has_current_video"))

        if not is_playlist:
            self.scope_all_radio.config(state="disabled")
            self.scope_range_radio.config(state="disabled")
            self.scope_current_radio.config(state="normal")
            if self.scope_var.get() != "current":
                self.scope_var.set("current")
            self.scope_current_radio.config(text="单个视频")
            self.range_entry.config(state="disabled")
            return

        self.scope_current_radio.config(text="仅下载当前视频")
        self.scope_all_radio.config(state="normal")
        self.scope_range_radio.config(state="normal")
        self.scope_current_radio.config(state="normal" if has_current else "disabled")
        if not has_current and self.scope_var.get() == "current":
            self.scope_var.set("all")
        self.range_entry.config(state="normal" if self.scope_var.get() == "range" else "disabled")

    def _set_busy(self, busy: bool, analyzing: bool = False) -> None:
        state = "disabled" if busy else "normal"
        self.detect_button.config(state=state)
        self.clear_button.config(state=state)
        self.download_button.config(state=state)
        self.url_entry.config(state="disabled" if busy else "normal")
        if busy:
            self.open_folder_button.config(state="disabled")
            self.change_folder_button.config(state="disabled")
            self.history_button.config(state="disabled")
        else:
            self.open_folder_button.config(state="normal")
            self.change_folder_button.config(state="normal")
            self.history_button.config(state="normal")
        self.scope_all_radio.config(state="disabled" if busy else "normal")
        self.scope_current_radio.config(state="disabled" if busy else "normal")
        self.scope_range_radio.config(state="disabled" if busy else "normal")
        self.range_entry.config(state="disabled" if busy else "normal")
        if not busy:
            self._update_scope_controls()

    def detect_link(self) -> None:
        url = self.url_var.get().strip()
        if not url:
            messagebox.showwarning("缺少网址", "请先粘贴 YouTube 视频或播放列表网址。")
            return
        if not self._is_youtube_url(url):
            messagebox.showwarning("网址格式错误", "请输入有效的 YouTube 网址。")
            return
        if YoutubeDL is None:
            self._show_missing_package()
            return
        if self.analysis_running or self.download_running:
            return

        self.analysis_running = True
        self.pending_download_after_analysis = False
        self._set_busy(True, analyzing=True)
        self.progress.config(value=0)
        self.detect_var.set("正在识别链接类型并读取播放列表信息……")
        self.status_var.set("正在检测 YouTube 链接，请稍候。")
        threading.Thread(target=self._analysis_worker, args=(url,), daemon=True).start()

    def _analysis_worker(self, url: str) -> None:
        errors: list[str] = []
        try:
            options = {
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                "extract_flat": "in_playlist",
                "noplaylist": False,
                "ignoreerrors": False,
                "socket_timeout": 25,
                "retries": 2,
                "logger": QueueLogger(self.message_queue, errors),
            }
            deno_path = self._find_runtime_binary("deno.exe")
            if deno_path:
                options["js_runtimes"] = {"deno": {"path": str(deno_path)}}

            with YoutubeDL(options) as ydl:
                info = ydl.extract_info(url, download=False)

            if not isinstance(info, dict):
                raise RuntimeError("yt-dlp 没有返回视频或播放列表信息。")

            playlist_id = extract_playlist_id(url) or info.get("playlist_id")
            video_id = extract_video_id(url)
            entries = info.get("entries")
            entry_count = None
            if entries is not None:
                if isinstance(entries, (list, tuple)):
                    entry_count = sum(1 for entry in entries if entry)
                else:
                    # 避免大型播放列表在检测阶段一次性占用大量内存。
                    entry_count = sum(1 for entry in entries if entry)

            reported_count = info.get("playlist_count") or info.get("n_entries")
            if reported_count:
                try:
                    reported_count = int(reported_count)
                except (TypeError, ValueError):
                    reported_count = None
            if entry_count is None:
                entry_count = reported_count
            elif entry_count == 0 and reported_count:
                entry_count = reported_count

            is_playlist = bool(
                playlist_id
                or info.get("_type") == "playlist"
                or info.get("_type") == "multi_video"
                or entries is not None
            )
            if not video_id and not is_playlist:
                video_id = str(info.get("id") or "") or None

            playlist_title = (
                info.get("title")
                or info.get("playlist_title")
                or (f"YouTube Playlist {playlist_id}" if playlist_id else "YouTube 播放列表")
            )
            metadata = {
                "is_playlist": is_playlist,
                "has_current_video": bool(video_id),
                "video_id": video_id,
                "playlist_id": str(playlist_id) if playlist_id else None,
                "playlist_title": str(playlist_title),
                "playlist_count": entry_count,
                "video_title": str(info.get("title") or "") if not is_playlist else "",
                "extractor": str(info.get("extractor_key") or info.get("extractor") or "YouTube"),
            }
            self.message_queue.put(("analysis_done", url, metadata))
        except Exception as exc:
            error_text = str(exc) or repr(exc)
            category = classify_error(error_text)
            self.message_queue.put(("analysis_failed", url, category, error_text))

    def _begin_download(self) -> None:
        url = self.url_var.get().strip()
        metadata = self.detected_info
        if not metadata or self.last_detected_url != url:
            self.pending_download_after_analysis = True
            self._start_analysis_for_download(url)
            return

        scope = self.scope_var.get()
        if not metadata.get("is_playlist"):
            scope = "current"
        if metadata.get("is_playlist") and scope == "current" and not metadata.get("has_current_video"):
            messagebox.showwarning("无法选择当前视频", "这个网址只包含播放列表，没有指定单独的视频。")
            return

        playlist_items = None
        if metadata.get("is_playlist") and scope == "range":
            try:
                playlist_items = parse_playlist_range(
                    self.range_var.get(), metadata.get("playlist_count")
                )
            except ValueError as exc:
                messagebox.showwarning("播放列表范围不正确", str(exc))
                return

        try:
            self.download_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("无法使用保存位置", f"无法建立或访问下载文件夹：\n{exc}")
            return

        selected_format = self.format_var.get()
        target_dir = self.download_dir
        self.download_running = True
        self._set_busy(True)
        self.progress.config(value=0)
        self.status_var.set("正在准备下载任务……")

        threading.Thread(
            target=self._download_worker,
            args=(url, selected_format, target_dir, metadata.copy(), scope, playlist_items),
            daemon=True,
        ).start()

    def start_download(self) -> None:
        url = self.url_var.get().strip()
        if not url:
            messagebox.showwarning("缺少网址", "请先粘贴 YouTube 视频或播放列表网址。")
            return
        if not self._is_youtube_url(url):
            messagebox.showwarning("网址格式错误", "请输入有效的 YouTube 网址。")
            return
        if YoutubeDL is None:
            self._show_missing_package()
            return
        if self.analysis_running or self.download_running:
            return

        self._begin_download()

    def _start_analysis_for_download(self, url: str) -> None:
        if YoutubeDL is None:
            self._show_missing_package()
            return
        self.analysis_running = True
        self.pending_download_after_analysis = True
        self._set_busy(True, analyzing=True)
        self.progress.config(value=0)
        self.detect_var.set("开始下载前需要先识别链接类型，正在检测……")
        self.status_var.set("正在读取视频 / 播放列表信息……")
        threading.Thread(target=self._analysis_worker, args=(url,), daemon=True).start()

    def _show_missing_package(self) -> None:
        messagebox.showerror(
            "缺少套件",
            '尚未安装 yt-dlp。\n\n请在终端执行：\npython -m pip install -U "yt-dlp[default]"',
        )

    @staticmethod
    def _find_runtime_binary(filename: str) -> Path | None:
        """查找随 EXE 打包的工具，或使用系统 PATH 中已安装的版本。"""
        candidates: list[Path] = []
        bundle_dir = getattr(sys, "_MEIPASS", None)
        if bundle_dir:
            candidates.append(Path(bundle_dir) / filename)
        executable_dir = Path(sys.executable).resolve().parent
        candidates.extend([
            executable_dir / filename,
            executable_dir / "assets" / filename,
        ])
        source_dir = Path(__file__).resolve().parent
        candidates.extend([
            source_dir / filename,
            source_dir / "assets" / filename,
        ])

        for candidate in candidates:
            if candidate.is_file():
                return candidate
        found = shutil.which(filename)
        return Path(found) if found else None

    def _download_worker(
        self,
        url: str,
        selected_format: str,
        target_dir: Path,
        metadata: dict,
        scope: str,
        playlist_items: str | None,
    ) -> None:
        errors: list[str] = []
        error_items: set[str] = set()
        history_records: list[dict] = []
        history_seen: set[str] = set()
        counter_lock = threading.Lock()

        def progress_hook(data: dict) -> None:
            status = data.get("status")
            info = data.get("info_dict") or {}
            if status == "downloading":
                downloaded = data.get("downloaded_bytes", 0) or 0
                total = data.get("total_bytes") or data.get("total_bytes_estimate")
                percent = (downloaded / total * 100) if total else None
                speed = data.get("speed")
                eta = data.get("eta")
                title = info.get("title") or "正在下载媒体文件"
                item_number = info.get("playlist_index")
                item_total = info.get("playlist_count") or metadata.get("playlist_count")
                self.message_queue.put(("progress", percent, speed, eta, title, item_number, item_total))
            elif status == "finished":
                title = info.get("title") or "媒体文件"
                self.message_queue.put(("status", f"{title} 已下载，正在合并或转换格式……"))
            elif status == "error":
                title = str(info.get("title") or info.get("id") or "未知项目")
                error_text = str(data.get("error") or "下载项目失败")
                with counter_lock:
                    error_items.add(title)
                    errors.append(f"{title}：{error_text}")
                self.message_queue.put(("item_error", classify_error(error_text), f"{title}：{error_text[:260]}"))

        def postprocessor_hook(data: dict) -> None:
            if data.get("status") != "finished":
                return
            info = data.get("info_dict") or {}
            video_id = str(info.get("id") or "")
            title = str(info.get("title") or "未知标题")
            unique_key = video_id or title
            with counter_lock:
                if unique_key in history_seen:
                    return
                history_seen.add(unique_key)
                record = {
                    "downloaded_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "title": title,
                    "video_id": video_id,
                    "format": selected_format.upper(),
                    "playlist": str(info.get("playlist_title") or metadata.get("playlist_title") or ""),
                    "saved_to": str(target_dir),
                    "file_path": str(info.get("filepath") or info.get("_filename") or ""),
                }
                history_records.append(record)
                count = len(history_records)
            self.message_queue.put(("item_done", count, title))

        is_playlist_download = bool(metadata.get("is_playlist") and scope in {"all", "range"})
        if is_playlist_download:
            playlist_title = metadata.get("playlist_title") or "YouTube 播放列表"
            output_template = str(
                target_dir / "%(playlist_title)s" / "%(playlist_index)03d - %(title)s [%(id)s].%(ext)s"
            )
            archive_key = metadata.get("playlist_id") or re.sub(r"[^A-Za-z0-9_-]+", "_", playlist_title)[:60]
        else:
            output_template = str(target_dir / "%(title)s [%(id)s].%(ext)s")
            archive_key = "single"

        safe_archive_key = re.sub(r"[^A-Za-z0-9_-]+", "_", str(archive_key))[:80] or "downloads"
        archive_path = target_dir / f".yt-dlp-archive-{safe_archive_key}-{selected_format}.txt"

        options: dict = {
            "outtmpl": output_template,
            "windowsfilenames": True,
            "overwrites": False,
            "continuedl": True,
            "retries": 10,
            "fragment_retries": 10,
            "file_access_retries": 3,
            "socket_timeout": 30,
            "quiet": True,
            "no_warnings": False,
            "logger": QueueLogger(self.message_queue, errors),
            "progress_hooks": [progress_hook],
            "postprocessor_hooks": [postprocessor_hook],
            "download_archive": str(archive_path),
            "ignoreerrors": is_playlist_download,
            "noplaylist": not is_playlist_download,
        }

        if is_playlist_download and scope == "range" and playlist_items:
            options["playlist_items"] = playlist_items

        ffmpeg_path = self._find_runtime_binary("ffmpeg.exe") or self._find_runtime_binary("ffmpeg")
        if ffmpeg_path:
            options["ffmpeg_location"] = str(ffmpeg_path.parent)

        deno_path = self._find_runtime_binary("deno.exe") or self._find_runtime_binary("deno")
        if deno_path:
            options["js_runtimes"] = {"deno": {"path": str(deno_path)}}

        if selected_format == "mp3":
            options.update({
                "format": "bestaudio/best",
                "postprocessors": [{
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                }],
            })
        else:
            options.update({
                "format": (
                    "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/"
                    "b[height<=1080][ext=mp4]/"
                    "bv*[height<=1080]+ba/b[height<=1080]"
                ),
                "merge_output_format": "mp4",
                "final_ext": "mp4",
                "postprocessors": [{
                    "key": "FFmpegVideoRemuxer",
                    "preferedformat": "mp4",
                }],
            })

        self.message_queue.put(("status", "任务开始：正在读取视频并准备下载……"))
        fatal_error: str | None = None
        result_code: int | None = None
        try:
            with YoutubeDL(options) as ydl:
                result_code = ydl.download([url])
            if result_code not in (None, 0) and not errors:
                errors.append(f"yt-dlp 返回错误代码：{result_code}")
        except Exception as exc:
            fatal_error = str(exc) or repr(exc)
            errors.append(fatal_error)

        try:
            self._append_history(history_records)
        except OSError as exc:
            errors.append(f"写入下载历史失败：{exc}")

        # Keep error messages unique, but retain different details from different playlist items.
        unique_errors: list[str] = []
        seen_errors: set[str] = set()
        for item in errors:
            text = str(item).strip()
            if text and text not in seen_errors:
                seen_errors.add(text)
                unique_errors.append(text)

        self.message_queue.put((
            "download_complete",
            {
                "records": history_records,
                "errors": unique_errors,
                "error_items": len(error_items),
                "fatal_error": fatal_error,
                "result_code": result_code,
                "target_dir": str(target_dir),
                "selected_format": selected_format,
                "playlist": metadata.get("playlist_title", "") if is_playlist_download else "",
                "is_playlist_download": is_playlist_download,
            },
        ))

    def _process_queue(self) -> None:
        try:
            while True:
                item = self.message_queue.get_nowait()
                kind = item[0]

                if kind == "progress":
                    _, percent, speed, eta, title, item_number, item_total = item
                    if percent is not None:
                        self.progress.config(value=max(0, min(100, percent)))
                        extra = f"当前文件：{percent:.1f}%"
                    else:
                        extra = "正在下载当前文件……"
                    if item_number:
                        total_text = f"/{item_total}" if item_total else ""
                        extra = f"第 {item_number}{total_text} 个 | " + extra
                    if speed:
                        extra += f" | {speed / 1024 / 1024:.2f} MB/s"
                    if eta is not None:
                        extra += f" | 剩余约 {eta} 秒"
                    self.status_var.set(f"{title} — {extra}")

                elif kind == "status":
                    self.status_var.set(item[1])

                elif kind == "item_error":
                    _, category, detail = item
                    self.status_var.set(f"播放列表项目出现错误（{category}）：{detail[:150]}")

                elif kind == "item_done":
                    _, count, title = item
                    self.status_var.set(f"已成功处理 {count} 个项目；最近完成：{title}")

                elif kind == "analysis_done":
                    _, url, metadata = item
                    self.analysis_running = False
                    self.detected_info = metadata
                    self.last_detected_url = url
                    self._update_detection_display(metadata)
                    self._set_busy(False)
                    if self.pending_download_after_analysis:
                        self.pending_download_after_analysis = False
                        self._begin_download()
                    else:
                        self.status_var.set("链接检测完成。请选择下载范围和格式，然后开始下载。")

                elif kind == "analysis_failed":
                    _, url, category, detail = item
                    self.analysis_running = False
                    self.pending_download_after_analysis = False
                    self.detected_info = None
                    self.last_detected_url = None
                    self.detect_var.set(f"链接检测失败：{category}")
                    self._set_busy(False)
                    messagebox.showerror(
                        f"链接检测失败：{category}",
                        f"{ERROR_HELP.get(category, ERROR_HELP['其他下载错误'])}\n\n错误详情：\n{detail}",
                    )
                    self.status_var.set("未能识别这个网址。请检查链接或稍后重试。")

                elif kind == "download_complete":
                    _, summary = item
                    self.download_running = False
                    self._set_busy(False)
                    self._show_download_result(summary)

        except queue.Empty:
            pass

        self.root.after(150, self._process_queue)

    def _update_detection_display(self, metadata: dict) -> None:
        if metadata.get("is_playlist"):
            count = metadata.get("playlist_count")
            count_text = f"共 {count} 个项目" if count is not None else "项目数量未能确定"
            title = metadata.get("playlist_title") or "未命名播放列表"
            if metadata.get("has_current_video"):
                detail = "链接同时包含当前视频和播放列表，可选择下载整个列表或仅下载当前视频。"
                self.scope_var.set("all")
            else:
                detail = "检测到播放列表链接，可下载完整列表或自定义项目范围。"
                self.scope_var.set("all")
            self.detect_var.set(f"识别结果：YouTube 播放列表｜{title}｜{count_text}\n{detail}")
            self.scope_hint_var.set("播放列表项目会按顺序命名，并保存在以播放列表名称建立的独立文件夹中。")
        else:
            title = metadata.get("video_title") or "单个视频"
            self.scope_var.set("current")
            self.detect_var.set(f"识别结果：单个 YouTube 视频｜{title}")
            self.scope_hint_var.set("这是单个视频链接，不包含播放列表。")
        self._update_scope_controls()

    def _show_download_result(self, summary: dict) -> None:
        records = summary.get("records", [])
        errors = summary.get("errors", [])
        fatal_error = summary.get("fatal_error")
        target_dir = summary.get("target_dir", str(self.download_dir))
        success_count = len(records)
        error_item_count = summary.get("error_items", 0)

        self.progress.config(value=100 if success_count else 0)
        if not errors and not fatal_error:
            if success_count:
                message = (
                    f"下载任务完成！\n\n成功处理：{success_count} 个文件\n"
                    f"保存位置：{target_dir}\n\n下载历史已更新。"
                )
                self.status_var.set(f"下载完成：成功处理 {success_count} 个文件。")
                messagebox.showinfo("下载完成", message)
            else:
                message = (
                    "任务已完成，但没有产生新的下载文件。\n\n"
                    "可能原因：这些项目之前已经下载过，已被重复检测自动跳过；"
                    "或者所选范围内没有可下载的项目。\n\n"
                    f"保存位置：{target_dir}"
                )
                self.status_var.set("任务完成：没有新文件，可能已全部下载过并被跳过。")
                messagebox.showinfo("没有新的下载文件", message)
            return

        first_error = fatal_error or (errors[0] if errors else "发生未知错误")
        category = classify_error(first_error)
        advice = ERROR_HELP.get(category, ERROR_HELP["其他下载错误"])
        details = []
        for error in errors[:5]:
            error_category = classify_error(error)
            details.append(f"[{error_category}] {error[:500]}")
        if fatal_error and fatal_error not in errors:
            details.insert(0, f"[{category}] {fatal_error[:500]}")
        detail_text = "\n\n".join(details) if details else "没有收到详细错误信息。"

        if success_count:
            self.status_var.set(
                f"下载部分完成：成功 {success_count} 个；错误记录 {len(errors)} 条。主要错误：{category}。"
            )
            title = "下载部分完成"
        else:
            self.status_var.set(f"下载失败：{category}。请查看错误详情。")
            title = f"下载失败：{category}"

        message = (
            f"成功处理：{success_count} 个文件\n"
            f"失败项目（可识别）：{error_item_count} 个\n"
            f"错误记录：{len(errors)} 条\n\n"
            f"主要错误类型：{category}\n"
            f"建议：{advice}\n\n"
            f"错误详情：\n{detail_text}\n\n"
            f"保存位置：{target_dir}"
        )
        messagebox.showwarning(title, message)

    def change_download_folder(self) -> None:
        selected = filedialog.askdirectory(
            title="选择下载文件的保存位置",
            initialdir=str(self.download_dir if self.download_dir.exists() else Path.home()),
            mustexist=True,
        )
        if not selected:
            return

        new_dir = Path(selected)
        if not new_dir.exists() or not new_dir.is_dir():
            messagebox.showerror("文件夹无效", "请选择一个已经存在的文件夹。")
            return

        self.download_dir = new_dir
        self.download_dir_var.set(f"保存位置：{self.download_dir}")
        try:
            self._save_download_dir()
            self.status_var.set("保存位置已更新；之后下载的 MP3 和 MP4 都会保存到这里。")
        except OSError as exc:
            messagebox.showwarning(
                "设置未能保存",
                f"本次运行会使用新位置，但无法保存设置供下次启动使用。\n\n{exc}",
            )
            self.status_var.set("保存位置已更新（但设置未能保存到下次启动）。")

    def open_download_folder(self) -> None:
        self._open_folder(self.download_dir)

    @staticmethod
    def _open_folder(path: Path) -> None:
        try:
            path.mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as exc:
            messagebox.showerror("无法打开文件夹", str(exc))

    def show_download_history(self) -> None:
        history = self._load_history()
        window = tk.Toplevel(self.root)
        window.title("下载历史")
        window.geometry("900x450")
        window.minsize(700, 320)
        window.transient(self.root)

        frame = ttk.Frame(window, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="最近成功下载的文件", font=("Segoe UI", 12, "bold")).pack(anchor="w", pady=(0, 8))

        columns = ("time", "format", "title", "playlist", "folder")
        tree = ttk.Treeview(frame, columns=columns, show="headings", height=14)
        tree.heading("time", text="下载时间")
        tree.heading("format", text="格式")
        tree.heading("title", text="视频 / 音频名称")
        tree.heading("playlist", text="播放列表")
        tree.heading("folder", text="保存位置")
        tree.column("time", width=150, minwidth=120)
        tree.column("format", width=65, minwidth=55, anchor="center")
        tree.column("title", width=245, minwidth=150)
        tree.column("playlist", width=180, minwidth=100)
        tree.column("folder", width=260, minwidth=150)

        scrollbar_y = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        scrollbar_x = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=scrollbar_y.set, xscrollcommand=scrollbar_x.set)
        tree.pack(side="top", fill="both", expand=True)
        scrollbar_y.place(relx=1.0, rely=0, relheight=0.87, anchor="ne")
        scrollbar_x.pack(fill="x")

        history_by_iid: dict[str, dict] = {}
        for index, record in enumerate(history[:MAX_HISTORY_ITEMS]):
            timestamp = str(record.get("downloaded_at", ""))
            if "T" in timestamp:
                timestamp = timestamp.replace("T", " ")[:19]
            values = (
                timestamp,
                record.get("format", ""),
                record.get("title", ""),
                record.get("playlist", ""),
                record.get("saved_to", ""),
            )
            iid = str(index)
            tree.insert("", "end", iid=iid, values=values)
            history_by_iid[iid] = record

        if not history:
            ttk.Label(frame, text="目前还没有下载历史。成功下载文件后会自动记录在这里。", foreground="#666666").pack(
                anchor="w", pady=(8, 0)
            )

        button_row = ttk.Frame(frame)
        button_row.pack(fill="x", pady=(10, 0))

        def open_selected_folder() -> None:
            selected = tree.selection()
            if not selected:
                messagebox.showinfo("尚未选择记录", "请先选择一条下载历史。", parent=window)
                return
            record = history_by_iid.get(selected[0], {})
            file_path = Path(str(record.get("file_path") or ""))
            folder = file_path.parent if file_path.is_file() else Path(str(record.get("saved_to") or self.download_dir))
            self._open_folder(folder)

        ttk.Button(button_row, text="打开所选记录的位置", command=open_selected_folder).pack(side="left")
        ttk.Button(button_row, text="关闭", command=window.destroy).pack(side="right")
        tree.bind("<Double-1>", lambda _event: open_selected_folder())


def main() -> None:
    root = tk.Tk()
    YouTubeDownloaderApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
