#!/usr/bin/env python3
"""视频下载模块

给定分享链接或整段分享文案（抖音 / 小红书 / X / TikTok / B站 / YouTube 等），
用 yt-dlp 下载视频到本地并返回 DownloadResult，供 pipeline / server 衔接分析流程。
下载失败时抛出 DownloadError（reason / hint / detail），由调用方提示用户手动下载后上传。

实测（yt-dlp 2026.10.26，2026-11）：
- X / Twitter、YouTube、B站、TikTok：无需 cookies 即可下载。YouTube 带 Chrome cookies 反而报
  "No video formats found"，因此所有平台都先不带 cookies，只在鉴权类错误时才用浏览器 cookies 重试。
- 抖音：yt-dlp 不带 cookies 报 "Fresh cookies are needed"，带 cookies 时详情接口也因缺少页面 JS 生成的签名
  （a_bogus）返回 403。兜底策略 douyin-browser：本机 Chrome 无头模式 + 全新临时 profile 渲染作品页，
  从 DOM 里取第一个 <video> 的 <source> 直链（无水印 1080p），带 Referer 直接下载。
  v.douyin.com 短链会跳到 yt-dlp 不支持的 iesdouyin 分享页，这里展开后改写为 www.douyin.com/video/<id>。
- 小红书：链接里的 xsec_token 有时效，过期或笔记不可见时报 "No video formats found"，需重新「分享→复制链接」。

用法（命令行）：
    python video_downloader.py "<链接或分享文案>" [--out-dir downloads] [--name 003] [--cookies-browser chrome]
"""
from __future__ import annotations

import argparse
import html
import http.client
import ipaddress
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urljoin, urlparse

from config import load_config
from domain import CancelToken, ErrorCode

PLATFORMS = ("douyin", "xiaohongshu", "x", "tiktok", "kuaishou", "bilibili", "youtube", "weibo", "other")

_URL_RE = re.compile(r"https?://[^\s，,。、；！？）)】」》\]\"'<>]+", re.IGNORECASE)

_PLATFORM_HOSTS = {
    "douyin": ("douyin.com", "iesdouyin.com"),
    "xiaohongshu": ("xiaohongshu.com", "xhslink.com"),
    "x": ("x.com", "twitter.com", "t.co"),
    "tiktok": ("tiktok.com",),
    "kuaishou": ("kuaishou.com", "chenzhongtech.com"),
    "bilibili": ("bilibili.com", "b23.tv"),
    "youtube": ("youtube.com", "youtu.be"),
    "weibo": ("weibo.com", "weibo.cn"),
}
_SHORT_HOSTS = ("v.douyin.com", "xhslink.com", "b23.tv", "t.co", "v.kuaishou.com")
_DOUYIN_ID_RE = re.compile(r"(?:/(?:share/)?video/|[?&](?:modal_id|vid)=)(\d{15,20})")
_UNSAFE_FILENAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
_DESKTOP_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
)
_CHROME_PATHS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
)
_CHROME_NAMES = ("google-chrome", "chromium", "chromium-browser", "microsoft-edge")
_BROWSER_TIMEOUT = 60

REASON_DOUYIN_COOKIES = "抖音需要浏览器 cookies"
REASON_XHS_EXPIRED = "小红书链接已过期或笔记不可见（xsec_token 有时效，也可能是图文笔记）"
REASON_NO_VIDEO = "帖子不含视频"
REASON_UNSUPPORTED = "暂不支持该链接（可能是图文作品或非视频页面）"
REASON_LOGIN = "需要登录可见"
REASON_FORBIDDEN = "平台拒绝访问（需要 cookies）"
REASON_NO_FORMATS = "未找到可下载的视频格式"
REASON_GONE = "链接失效或作品已删除"
REASON_NETWORK = "网络超时"
REASON_UNKNOWN = "下载失败"
REASON_CANCELLED = "任务已取消"
_COOKIE_RETRY_REASONS = {REASON_DOUYIN_COOKIES, REASON_XHS_EXPIRED, REASON_LOGIN, REASON_FORBIDDEN, REASON_NO_FORMATS}
_REASON_CODES = {
    REASON_DOUYIN_COOKIES: ErrorCode.DOWNLOAD_COOKIES_REQUIRED,
    REASON_XHS_EXPIRED: ErrorCode.DOWNLOAD_XHS_EXPIRED,
    REASON_NO_VIDEO: ErrorCode.DOWNLOAD_NO_VIDEO,
    REASON_UNSUPPORTED: ErrorCode.DOWNLOAD_UNSUPPORTED,
    REASON_LOGIN: ErrorCode.DOWNLOAD_LOGIN_REQUIRED,
    REASON_FORBIDDEN: ErrorCode.DOWNLOAD_FORBIDDEN,
    REASON_NO_FORMATS: ErrorCode.DOWNLOAD_NO_FORMATS,
    REASON_GONE: ErrorCode.DOWNLOAD_GONE,
    REASON_NETWORK: ErrorCode.DOWNLOAD_TIMEOUT,
    REASON_UNKNOWN: ErrorCode.DOWNLOAD_FAILED,
    REASON_CANCELLED: ErrorCode.JOB_CANCELLED,
}

_ERROR_RULES = (
    (re.compile(r"Fresh cookies"), REASON_DOUYIN_COOKIES),
    (re.compile(r"No video could be found|There's no video|does not contain (?:a )?video", re.I), REASON_NO_VIDEO),
    (re.compile(r"Unsupported URL"), REASON_UNSUPPORTED),
    (re.compile(r"log ?in|sign in|authenticat|private|confirm your age|members[- ]only", re.I), REASON_LOGIN),
    (re.compile(r"HTTP Error (?:403|412)|Forbidden", re.I), REASON_FORBIDDEN),
    (re.compile(r"No video formats found|Requested format is not available"), REASON_NO_FORMATS),
    (re.compile(r"not available|unavailable|removed|deleted|HTTP Error 404|does not exist", re.I), REASON_GONE),
    (re.compile(r"timed out|timeout|超时|Connection reset|Temporary failure|unreachable|getaddrinfo", re.I),
     REASON_NETWORK),
)

_HINTS = {
    "douyin": "在抖音 App「分享 → 保存本地」，把视频 AirDrop / 传到电脑后上传。",
    "xiaohongshu": "在小红书 App 或网页重新「分享 → 复制链接」后再提交（xsec_token 有时效）；\n"
                   "或在 App 里长按视频「保存视频」，传到电脑后上传。",
    "x": "确认帖子含视频且公开可见；需登录的帖子请设置 VCA_COOKIES_BROWSER=chrome（浏览器已登录 X）后重试，\n"
         "或手动保存视频后上传。",
}
_DEFAULT_HINT = "设置 VCA_COOKIES_BROWSER=chrome（浏览器已登录该平台）后重试；仍失败请手动下载视频后上传。"
_NETWORK_HINT = "检查网络或代理后重试；仍失败请手动下载视频后上传。"
_NO_BROWSER_HINT = "安装 Chrome 或设置 VCA_CHROME_PATH 可启用自动下载。"


@dataclass
class DownloadResult:
    path: str
    url: str
    platform: str
    title: str
    uploader: str
    duration: float | None
    strategy: str


class DownloadError(RuntimeError):
    def __init__(
        self,
        platform: str,
        reason: str,
        hint: str,
        detail: str = "",
        code: str | None = None,
    ):
        super().__init__(reason)
        self.platform = platform
        self.reason = reason
        self.hint = hint
        self.detail = detail[-2000:]
        self.code = code if code is not None else error_code_for_reason(reason)


class UrlValidationError(ValueError):
    def __init__(self, message: str, code: ErrorCode):
        super().__init__(message)
        self.code = code


class _BrowserFailed(Exception):
    pass


def extract_url(text: str) -> str | None:
    """从一段文本（可能是整段分享文案）里提取第一个 http/https 链接。"""
    if not text:
        return None
    m = _URL_RE.search(text.strip())
    return m.group(0) if m else None


def detect_platform(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    for platform, domains in _PLATFORM_HOSTS.items():
        if any(host == d or host.endswith("." + d) for d in domains):
            return platform
    return "other"


def is_safe_url(url: str) -> bool:
    """必须是 http/https，且不指向本地/内网/保留地址（SSRF 基本防护，含数字形式 IP 与 IPv6）。"""
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not host:
        return False
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return ":" not in host and not all(re.fullmatch(r"0x[0-9a-f]*|\d+", part) for part in host.split("."))
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global


def _url_error_code(url: str) -> ErrorCode:
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return ErrorCode.INVALID_URL
    if parsed.scheme not in ("http", "https") or not host:
        return ErrorCode.INVALID_URL
    return ErrorCode.UNSAFE_URL


def error_code_for_reason(reason: str) -> ErrorCode:
    return _REASON_CODES.get(reason, ErrorCode.DOWNLOAD_FAILED)


def classify_error_code(output: str, platform: str) -> ErrorCode:
    reason, _ = classify_error(output, platform)
    return error_code_for_reason(reason)


def _check_cancelled(cancel: CancelToken | None, platform: str = "other") -> None:
    if cancel is not None and cancel.is_cancelled:
        raise DownloadError(platform, REASON_CANCELLED, "", "任务已取消", code=ErrorCode.JOB_CANCELLED)


def normalize_url(url: str) -> str:
    """抖音分享页 / modal_id 等形态改写为 yt-dlp 支持的 www.douyin.com/video/<id>。"""
    if detect_platform(url) == "douyin":
        m = _DOUYIN_ID_RE.search(url)
        if m:
            return f"https://www.douyin.com/video/{m.group(1)}"
    return url


def classify_error(output: str, platform: str) -> tuple[str, str]:
    """把 yt-dlp 的报错输出映射为中文 reason 与可操作的 hint。"""
    if platform == "xiaohongshu" and "No video formats found" in output:
        return REASON_XHS_EXPIRED, _HINTS["xiaohongshu"]
    reason = next((r for pattern, r in _ERROR_RULES if pattern.search(output)), REASON_UNKNOWN)
    if reason == REASON_NETWORK:
        return reason, _NETWORK_HINT
    return reason, _HINTS.get(platform, _DEFAULT_HINT)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_safe_url(newurl):
            raise _BrowserFailed(f"直链跳转到不安全地址：{newurl!r}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _expand_url(url: str, platform: str, timeout: float, *, cancel: CancelToken | None = None) -> str:
    """逐跳展开短链，每一跳都做 SSRF 校验。"""
    opener = urllib.request.build_opener(_NoRedirect)
    for _ in range(5):
        _check_cancelled(cancel, platform)
        if (urlparse(url).hostname or "").lower() not in _SHORT_HOSTS:
            return url
        req = urllib.request.Request(url, headers={"User-Agent": _MOBILE_UA})
        try:
            with opener.open(req, timeout=timeout):
                return url
        except urllib.error.HTTPError as e:
            location = e.headers.get("Location")
            if e.code not in (301, 302, 303, 307, 308) or not location:
                raise DownloadError(platform, REASON_GONE, _HINTS.get(platform, _DEFAULT_HINT),
                                    f"短链展开失败：HTTP {e.code}", code=ErrorCode.DOWNLOAD_GONE) from e
            url = urljoin(url, location)
        except (urllib.error.URLError, TimeoutError) as e:
            raise DownloadError(platform, REASON_NETWORK, _NETWORK_HINT, f"短链展开失败：{e}",
                                code=ErrorCode.DOWNLOAD_TIMEOUT) from e
        if not is_safe_url(url):
            raise UrlValidationError(
                f"短链跳转到不安全地址（非 http/https 或本地/内网），已拒绝：{url!r}",
                code=_url_error_code(url),
            )
    return url


def _yt_dlp_command() -> list[str]:
    exe = shutil.which("yt-dlp")
    if exe:
        return [exe]
    try:
        subprocess.run([sys.executable, "-m", "yt_dlp", "--version"], check=True, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError("未检测到 yt-dlp。请先安装：brew install yt-dlp 或 pip install yt-dlp") from e
    return [sys.executable, "-m", "yt_dlp"]


def build_command(base: list[str], url: str, out_dir: str, name: str | None,
                  cookies_browser: str | None, temp_dir: str) -> list[str]:
    """优先 ≤1080p 的 H.264 + AAC（浏览器/ffmpeg 兼容最好），统一输出 mp4；中间文件放 temp_dir，失败不留残骸。"""
    out_tmpl = f"{name.replace('%', '%%')}.%(ext)s" if name else "%(title).80s [%(id)s].%(ext)s"
    cmd = [
        *base,
        "--no-playlist",
        "-f", "bv*+ba/b",
        "-S", "res:1080,vcodec:h264,acodec:aac",
        "--merge-output-format", "mp4",
        "--remux-video", "mp4",
        "-P", out_dir,
        "-P", f"temp:{temp_dir}",
        "-o", out_tmpl,
        "--print", "before_dl:VCA_META %(.{webpage_url,duration,uploader,title})j",
        "--print", "after_move:VCA_FILE %(filepath)s",
        "--progress", "--newline",
        "--progress-template", "download:VCA_PROGRESS %(progress._percent_str)s",
        "--no-warnings",
        "--no-color",
    ]
    if cookies_browser:
        cmd += ["--cookies-from-browser", cookies_browser]
    return [*cmd, url]


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass


class _Progress:
    """约每 10% 转发一行进度；百分比大幅回落（下一个音视频流开始）时重新计数，HLS 分片的小幅回跳不算。"""

    def __init__(self, emit: Callable[[str], None]):
        self.emit = emit
        self.last = 0.0
        self.next = 10.0

    def update(self, pct: float) -> None:
        if pct + 50 < self.last:
            self.next = 10.0
        self.last = pct
        if pct >= self.next:
            self.emit(f"[video_downloader] 下载进度 {pct:.0f}%")
            self.next = (pct // 10 + 1) * 10


def _run(
    cmd: list[str],
    timeout: float,
    emit: Callable[[str], None],
    *,
    cancel: CancelToken | None = None,
) -> tuple[int, dict, str, str]:
    """运行 yt-dlp，节流转发进度，超时连同 ffmpeg 子进程一起终止。返回 (退出码, 元数据, 文件路径, 输出尾部)。"""
    _check_cancelled(cancel)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", bufsize=1, start_new_session=True)
    timed_out = threading.Event()
    cancelled = threading.Event()

    def on_timeout() -> None:
        timed_out.set()
        _kill_group(proc)

    def on_cancel() -> None:
        cancelled.set()
        _kill_group(proc)

    timer = threading.Timer(timeout, on_timeout)
    timer.start()
    unregister = cancel.on_cancel(on_cancel) if cancel is not None else (lambda: None)
    meta: dict = {}
    path = ""
    tail: list[str] = []
    progress = _Progress(emit)
    try:
        for raw in proc.stdout:
            line = raw.rstrip("\n")
            if line.startswith("VCA_PROGRESS "):
                m = re.search(r"(\d+(?:\.\d+)?)%", line)
                if m:
                    progress.update(float(m.group(1)))
            elif line.startswith("VCA_META "):
                try:
                    meta = json.loads(line[len("VCA_META "):])
                except json.JSONDecodeError:
                    meta = {}
            elif line.startswith("VCA_FILE "):
                path = line[len("VCA_FILE "):].strip()
            elif line.strip():
                tail = [*tail[-39:], line]
        proc.wait()
    finally:
        timer.cancel()
        unregister()
        if proc.poll() is None:
            _kill_group(proc)
            proc.wait()
        if proc.stdout is not None:
            proc.stdout.close()
    if cancelled.is_set() or (cancel is not None and cancel.is_cancelled):
        raise DownloadError("other", REASON_CANCELLED, "", "任务已取消", code=ErrorCode.JOB_CANCELLED)
    if timed_out.is_set():
        return -1, meta, "", "\n".join([*tail, f"下载超时（超过 {timeout:.0f}s），已终止"])
    return proc.returncode, meta, path, "\n".join(tail)


def _to_float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def find_chrome() -> str | None:
    """VCA_CHROME_PATH 优先，其次 macOS 常见安装路径，再次 PATH 里的 Chrome / Chromium / Edge。"""
    candidates = (load_config().download.chrome_path, *_CHROME_PATHS, *map(shutil.which, _CHROME_NAMES))
    return next((p for p in candidates if p and os.path.isfile(p) and os.access(p, os.X_OK)), None)


def _attr(tag: str, name: str) -> str:
    m = re.search(rf'\s{name}="([^"]*)"', tag)
    return html.unescape(m.group(1)) if m else ""


def _douyin_uploader(page: str) -> str:
    for block in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', page, re.S):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        items = data.get("itemListElement") if isinstance(data, dict) else None
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict) and "/user/" in str(item.get("item", "")):
                return str(item.get("name") or "")
    return ""


def parse_douyin_dom(page: str, aweme_id: str) -> dict | None:
    """解析无头浏览器渲染出的抖音作品页，返回 {url, title, uploader, sources}。

    canonical 不是该作品（多半是验证码 / 跳转页）或第一个带 <source> 的 <video> 里没有安全直链时返回 None。
    """
    link = re.search(r'<link\b[^>]*\srel="canonical"[^>]*>', page)
    canonical = _attr(link.group(0), "href") if link else ""
    if detect_platform(canonical) != "douyin" or urlparse(canonical).path.rstrip("/") != f"/video/{aweme_id}":
        return None
    videos = (m.group(1) for m in re.finditer(r"<video\b[^>]*>(.*?)</video>", page, re.S))
    inner = next((video for video in videos if "<source" in video), "")
    sources = [src for tag in re.findall(r"<source\b[^>]*>", inner) if is_safe_url(src := _attr(tag, "src"))]
    if not sources:
        return None
    title = re.search(r"<title[^>]*>(.*?)</title>", page, re.S)
    return {
        "url": canonical,
        "title": re.sub(r"\s*-\s*抖音$", "", html.unescape(title.group(1)).strip()) if title else "",
        "uploader": _douyin_uploader(page),
        "sources": sources,
    }


def _render_page(
    chrome: str,
    url: str,
    timeout: float,
    *,
    cancel: CancelToken | None = None,
) -> str:
    """无头浏览器 + 全新临时 profile 渲染页面并返回 DOM（页面 JS 会生成详情接口签名），超时连同子进程一起终止。"""
    _check_cancelled(cancel, "douyin")
    cancelled = threading.Event()
    with tempfile.TemporaryDirectory(prefix="vca-chrome-", ignore_cleanup_errors=True) as profile:
        proc = subprocess.Popen(
            [chrome, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
             f"--user-data-dir={profile}", "--window-size=1280,900", f"--user-agent={_DESKTOP_UA}",
             "--virtual-time-budget=15000", "--dump-dom", url],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)

        def on_cancel() -> None:
            cancelled.set()
            _kill_group(proc)

        unregister = cancel.on_cancel(on_cancel) if cancel is not None else (lambda: None)
        try:
            with proc:
                try:
                    out, _ = proc.communicate(timeout=timeout)
                except subprocess.TimeoutExpired:
                    out = None
                    _kill_group(proc)
                    proc.communicate()
        finally:
            unregister()
            _kill_group(proc)
            if proc.poll() is None:
                proc.wait()
        if cancelled.is_set() or (cancel is not None and cancel.is_cancelled):
            raise DownloadError("douyin", REASON_CANCELLED, "", "任务已取消", code=ErrorCode.JOB_CANCELLED)
        if out is None:
            raise _BrowserFailed(f"浏览器渲染超时（超过 {timeout:.0f}s），已终止")
    return out.decode("utf-8", "replace")


def _fetch(
    src: str,
    dest: str,
    emit: Callable[[str], None],
    deadline: float,
    *,
    cancel: CancelToken | None = None,
) -> None:
    """流式下载直链：先写 .part 再改名，进度节流输出；超时或失败不留残留文件。"""
    _check_cancelled(cancel, "douyin")
    req = urllib.request.Request(src, headers={"User-Agent": _DESKTOP_UA, "Referer": "https://www.douyin.com/"})
    part = dest + ".part"
    unregister = lambda: None  # noqa: E731
    try:
        with urllib.request.build_opener(_SafeRedirect).open(req, timeout=30) as resp, open(part, "wb") as fh:
            if cancel is not None:
                def close_resp() -> None:
                    try:
                        resp.close()
                    except Exception:
                        pass
                unregister = cancel.on_cancel(close_resp)
            _check_cancelled(cancel, "douyin")
            content_type = resp.headers.get("Content-Type", "")
            if content_type.startswith(("text/", "application/json")):
                raise _BrowserFailed(f"直链返回的不是视频（{content_type}）")
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            progress = _Progress(emit)
            while chunk := resp.read(1 << 16):
                _check_cancelled(cancel, "douyin")
                if time.monotonic() > deadline:
                    raise _BrowserFailed("下载超时，已终止")
                fh.write(chunk)
                done += len(chunk)
                if total:
                    progress.update(done * 100 / total)
            _check_cancelled(cancel, "douyin")
        if total and done < total:
            raise _BrowserFailed(f"下载不完整（{done}/{total} 字节）")
        os.replace(part, dest)
    except Exception:
        if cancel is not None and cancel.is_cancelled:
            raise DownloadError("douyin", REASON_CANCELLED, "", "任务已取消", code=ErrorCode.JOB_CANCELLED) from None
        raise
    finally:
        unregister()
        if os.path.exists(part):
            os.remove(part)


def _probe_duration(path: str) -> float | None:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                              "default=noprint_wrappers=1:nokey=1", path],
                             capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return _to_float(out.strip())


def _douyin_browser(chrome: str, aweme_id: str, out_dir: str, name: str | None,
                    emit: Callable[[str], None], deadline: float,
                    *, cancel: CancelToken | None = None) -> DownloadResult:
    _check_cancelled(cancel, "douyin")
    remaining = deadline - time.monotonic()
    if remaining < 20:
        raise _BrowserFailed("剩余时间不足，未尝试")
    emit("[video_downloader] 尝试 douyin-browser：无头浏览器渲染作品页")
    browser_timeout = load_config().download.browser_timeout_s
    target_url = f"https://www.douyin.com/video/{aweme_id}"
    if cancel is not None:
        page_html = _render_page(chrome, target_url, min(browser_timeout, remaining), cancel=cancel)
    else:
        page_html = _render_page(chrome, target_url, min(browser_timeout, remaining))
    info = parse_douyin_dom(page_html, aweme_id)
    if not info:
        raise _BrowserFailed("页面里没有该作品的视频直链（可能遇到验证码、作品不可见或不是视频）")
    stem = name or f"{_UNSAFE_FILENAME_RE.sub('_', info['title'])[:80].strip(' ._')} [{aweme_id}]".lstrip()
    dest = os.path.abspath(os.path.join(out_dir, f"{stem}.mp4"))
    failures = []
    for src in info["sources"]:
        _check_cancelled(cancel, "douyin")
        try:
            if cancel is not None:
                _fetch(src, dest, emit, deadline, cancel=cancel)
            else:
                _fetch(src, dest, emit, deadline)
            break
        except (OSError, http.client.HTTPException, _BrowserFailed) as e:
            failures.append(f"{urlparse(src).hostname}：{e}")
    else:
        raise _BrowserFailed("直链下载失败：" + "；".join(failures))
    emit(f"[video_downloader] 下载完成 -> {dest}")
    return DownloadResult(path=dest, url=info["url"], platform="douyin", title=info["title"],
                          uploader=info["uploader"], duration=_probe_duration(dest), strategy="douyin-browser")


def _douyin_fallback(url: str, out_dir: str, name: str | None, emit: Callable[[str], None],
                     deadline: float, error: DownloadError,
                     *, cancel: CancelToken | None = None) -> DownloadResult:
    """yt-dlp 失败后的抖音兜底；仍失败则保留 yt-dlp 的 reason，detail 附上两种方式的失败摘要。"""
    _check_cancelled(cancel, "douyin")
    m = _DOUYIN_ID_RE.search(url)
    if not m:
        raise error
    chrome = find_chrome()
    if not chrome:
        raise DownloadError("douyin", error.reason, f"{_NO_BROWSER_HINT}\n{_HINTS['douyin']}",
                            error.detail, code=error.code)
    try:
        return _douyin_browser(chrome, m.group(1), out_dir, name, emit, deadline, cancel=cancel)
    except (_BrowserFailed, OSError) as e:
        emit(f"[video_downloader] douyin-browser 失败：{e}")
        raise DownloadError("douyin", error.reason, _HINTS["douyin"],
                            f"[yt-dlp]\n{error.detail}\n[douyin-browser] {e}", code=error.code) from None


def download_video(
    url_or_text: str,
    out_dir: str = "downloads",
    name: str | None = None,
    *,
    cookies_browser: str | None = None,
    log: Callable[[str], None] | None = None,
    timeout: int | None = None,
    cancel: CancelToken | None = None,
) -> DownloadResult:
    """下载视频到 out_dir；name 给定时输出为 <out_dir>/<name>.mp4。

    cookies_browser 为 None 时读环境变量 VCA_COOKIES_BROWSER（空字符串表示不用 cookies）。
    先不带 cookies 下载，遇鉴权类错误且配置了浏览器时再带 cookies 重试一次；抖音仍失败时走 douyin-browser 兜底。
    失败抛 DownloadError；链接不合法或指向本地/内网地址抛 ValueError。
    """
    emit = log or print
    cfg = load_config()
    resolved_timeout = cfg.download.timeout_s if timeout is None else timeout
    url = extract_url(url_or_text) or url_or_text.strip()
    initial_platform = detect_platform(url) if url else "other"
    _check_cancelled(cancel, initial_platform)
    if not is_safe_url(url):
        raise UrlValidationError(
            f"链接不合法或指向本地/内网地址，已拒绝：{url!r}\n仅支持公网 http/https 视频链接。",
            code=_url_error_code(url),
        )
    deadline = time.monotonic() + resolved_timeout
    url = normalize_url(_expand_url(url, initial_platform, min(15, resolved_timeout), cancel=cancel))
    platform = detect_platform(url)
    _check_cancelled(cancel, platform)
    if cookies_browser is None:
        cookies_browser = cfg.download.cookies_browser
    os.makedirs(out_dir, exist_ok=True)
    base = _yt_dlp_command()

    error = DownloadError(platform, REASON_NETWORK, _NETWORK_HINT, "超出下载时限", code=ErrorCode.DOWNLOAD_TIMEOUT)
    for browser in (None, cookies_browser) if cookies_browser else (None,):
        _check_cancelled(cancel, platform)
        remaining = deadline - time.monotonic()
        if remaining < 5:
            break
        strategy = f"yt-dlp+cookies:{browser}" if browser else "yt-dlp"
        emit(f"[video_downloader] 尝试 {strategy}：{url}")
        with tempfile.TemporaryDirectory(prefix="vca-dl-") as temp_dir:
            cmd = build_command(base, url, out_dir, name, browser, temp_dir)
            try:
                if cancel is not None:
                    code, meta, path, tail = _run(cmd, remaining, emit, cancel=cancel)
                else:
                    code, meta, path, tail = _run(cmd, remaining, emit)
            except DownloadError as exc:
                if exc.code == ErrorCode.JOB_CANCELLED:
                    raise DownloadError(platform, exc.reason, exc.hint, exc.detail, code=ErrorCode.JOB_CANCELLED) from None
                raise
        if code == 0 and path and os.path.isfile(path):
            path = os.path.abspath(path)
            emit(f"[video_downloader] 下载完成 -> {path}")
            return DownloadResult(
                path=path,
                url=meta.get("webpage_url") or url,
                platform=platform,
                title=meta.get("title") or "",
                uploader=meta.get("uploader") or "",
                duration=_to_float(meta.get("duration")),
                strategy=strategy,
            )
        reason, hint = classify_error(tail, platform)
        error = DownloadError(platform, reason, hint, tail, code=error_code_for_reason(reason))
        emit(f"[video_downloader] {strategy} 失败：{reason}")
        if reason not in _COOKIE_RETRY_REASONS:
            break
    if platform == "douyin":
        return _douyin_fallback(url, out_dir, name, emit, deadline, error, cancel=cancel)
    raise error


def main() -> None:
    parser = argparse.ArgumentParser(description="从分享链接下载视频到本地")
    parser.add_argument("url", help="视频链接，或包含链接的整段分享文案")
    parser.add_argument("--out-dir", default="downloads", help="下载目录（默认 downloads）")
    parser.add_argument("--name", default=None, help="可选，输出文件名（不含扩展名），如 003")
    parser.add_argument("--cookies-browser", default=None,
                        help="鉴权失败时用哪个浏览器的 cookies 重试（如 chrome；默认读 VCA_COOKIES_BROWSER）")
    args = parser.parse_args()

    try:
        result = download_video(args.url, out_dir=args.out_dir, name=args.name, cookies_browser=args.cookies_browser)
    except DownloadError as e:
        print(f"❌ {e.reason}\n💡 {e.hint}", file=sys.stderr)
        sys.exit(2)
    except ValueError as e:
        print(f"❌ {e}", file=sys.stderr)
        sys.exit(2)
    print(result.path)


if __name__ == "__main__":
    main()
