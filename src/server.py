#!/usr/bin/env python3
"""
server.py

本地服务：粘贴视频链接 / 上传视频 → 后台跑 pipeline → 在 output/index.html 工作台看进度与报告。

  python src/server.py [--host 127.0.0.1] [--port 8765] [--workers 1] [--open]

只对外提供 /api/* 与 output/、downloads/、goodcase/ 三个目录的静态文件；默认只绑本机。
job 状态持久化在 output/.jobs.json，重启后恢复；DELETE /api/jobs/<id> 只移出任务列表，不删案例文件。
修改意见：POST /api/cases/<case>/feedback-files 上传问题图 / 视频，POST /api/cases/<case>/revisions 提交意见
（排成 kind=revise 的 job），GET 同路径列出各轮，POST /api/cases/<case>/revisions/<rN>/restore 恢复到该轮修改前。
"""
from __future__ import annotations

import argparse
import functools
import inspect
import json
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import webbrowser
from collections.abc import Callable, Collection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Protocol
from urllib.parse import parse_qs, unquote, urlsplit

import pipeline
import revisions
from agent_runner import available_clis
from config import load_config, write_json_atomic
from domain import (
    ACTIVE_JOB_STATUSES,
    BUSY_JOB_STATUSES,
    CancelToken,
    ErrorCode,
    JobKind,
    JobStatus,
    RETRYABLE_JOB_STATUSES,
)
from logging_setup import configure_logging, get_logger
from pipeline import ANALYZERS, DEFAULT_ANALYZER, PROJECT_ROOT, VIDEO_EXTS, Case, Job

ACTIVE = ACTIVE_JOB_STATUSES
STATIC_ROOTS = ("output", "downloads", "goodcase")
MAX_UPLOAD = 2 * 1024 ** 3
MAX_JSON = 64 * 1024
KEEP_JOBS = 50
CHUNK = 256 * 1024
JOB_RE = re.compile(r"/api/jobs/([0-9a-f]{12})(?:/(upload|retry))?")
CASE_API_RE = re.compile(r"/api/cases/([^/]+)/(feedback-files|revisions)")
RESTORE_RE = re.compile(r"/api/cases/([^/]+)/revisions/([^/]+)/restore")
FEEDBACK_TYPES = "jpg / jpeg / png / webp 图片或 mp4 / mov / webm 视频"
NO_CACHE = (".html", ".json")
MIME = {
    ".html": "text/html; charset=utf-8", ".json": "application/json; charset=utf-8",
    ".md": "text/markdown; charset=utf-8", ".txt": "text/plain; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
    ".gif": "image/gif", ".svg": "image/svg+xml",
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm",
    ".mkv": "video/x-matroska", ".mp3": "audio/mpeg", ".m4a": "audio/mp4",
}
VIDEO_TYPES = " / ".join(e[1:] for e in VIDEO_EXTS)
_STATUS_ERROR_CODES: dict[int, ErrorCode] = {
    400: ErrorCode.BAD_REQUEST,
    403: ErrorCode.FORBIDDEN,
    404: ErrorCode.NOT_FOUND,
    409: ErrorCode.CONFLICT,
    411: ErrorCode.LENGTH_REQUIRED,
    413: ErrorCode.PAYLOAD_TOO_LARGE,
    500: ErrorCode.INTERNAL_ERROR,
}
_logger = get_logger("server")


def _parse_api_path(path: str) -> tuple[str, int]:
    """剥离 /api/v1 前缀并返回 (归一化路径, api_version)。"""
    if path == "/api/v1":
        return "/api/", 1
    if path.startswith("/api/v1/"):
        return "/api/" + path[len("/api/v1/"):], 1
    return path, 0


def parse_range(header: str, size: int) -> tuple[int, int] | None:
    """单段 `bytes=a-b` / `bytes=a-` / `bytes=-n` → 闭区间；不可满足时返回 None。"""
    m = re.fullmatch(r"bytes=([0-9]*)-([0-9]*)", header.strip())
    if not m or not (m.group(1) or m.group(2)) or size == 0:
        return None
    if m.group(1):
        start = int(m.group(1))
        end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
    else:
        start, end = max(size - int(m.group(2)), 0), size - 1
    return (start, end) if start <= end and start < size else None


def upload_name(raw: str | None) -> str:
    name = re.split(r"[\\/]", raw or "")[-1]
    return re.sub(r"[\x00-\x1f\x7f]", "", name).strip()[:200]


@functools.cache
def yt_dlp_version() -> str | None:
    exe = shutil.which("yt-dlp")
    if not exe:
        return None
    try:
        done = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() or None


def health() -> dict:
    cfg = load_config()
    return {
        "ok": True,
        "tools": {"yt_dlp": yt_dlp_version(), "ffmpeg": shutil.which("ffmpeg") is not None},
        "analyzers": {name: spec.is_available(cfg) for name, spec in pipeline.ANALYZER_REGISTRY.items()},
        "agent_clis": available_clis(),
        "cookies_browser": cfg.download.cookies_browser or None,
    }


def port_taken(host: str, port: int) -> bool:
    """端口上已有进程在监听（含 *:<port> 通配绑定）时返回 True。

    macOS 上另一进程绑了 *:<port> 时，本服务绑 127.0.0.1:<port> 仍会成功，请求会被两边分流，所以启动前先连一下。
    """
    targets = {"127.0.0.1", "::1"} | ({host} if host not in ("", "0.0.0.0", "::") else set())
    for target in targets:
        try:
            with socket.create_connection((target, port), timeout=0.5):
                return True
        except OSError:
            continue
    return False


class JobRepository(Protocol):
    def load_all(self) -> list[dict]: ...
    def save_all(self, jobs: list[dict]) -> None: ...


class JsonFileJobRepository:
    """基于 JSON 文件的 job 仓储：读兼容 list 与 {schema:1, jobs:[...]}，写保持顶层 list。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def load_all(self) -> list[dict]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if isinstance(raw, list):
            return [item for item in raw if isinstance(item, dict)]
        if isinstance(raw, dict) and isinstance(raw.get("jobs"), list):
            return [item for item in raw["jobs"] if isinstance(item, dict)]
        return []

    def save_all(self, jobs: list[dict]) -> None:
        write_json_atomic(self.path, jobs)


def _runner_accepts_cancel(runner) -> bool:
    try:
        params = inspect.signature(runner).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        param.kind == inspect.Parameter.VAR_KEYWORD or param.name == "cancel"
        for param in params
    )


class JobStore:
    """内存 job 表 + 持久化仓储 + 工作线程队列。"""

    def __init__(
        self,
        root: Path = PROJECT_ROOT,
        runner=pipeline.run_job,
        *,
        repo: JobRepository | None = None,
        on_job_event: Callable[[dict], None] | None = None,
    ):
        self.root = root
        self.path = root / "output" / ".jobs.json"
        self.repo: JobRepository = repo if repo is not None else JsonFileJobRepository(self.path)
        self.runner = runner
        self.on_job_event = on_job_event
        self.jobs: dict[str, Job] = {}
        self.queue: queue.Queue[str] = queue.Queue()
        self.lock = threading.RLock()
        self.busy: set[str] = set()
        self.case_busy: set[str] = set()
        self._cancels: dict[str, CancelToken] = {}
        self._load()

    def _emit_event(self, job: Job) -> None:
        if self.on_job_event is None:
            return
        try:
            self.on_job_event(job.to_dict())
        except Exception as exc:  # noqa: BLE001
            _logger.warning(
                "Job event callback failed: %s",
                exc,
                extra={"job_id": job["id"], "case_id": job["case_id"]},
            )

    def _on_job_change(self, job: Job) -> None:
        self.save(job)
        self._emit_event(job)

    def _load(self) -> None:
        items = self.repo.load_all()
        if not items:
            return
        for item in items:
            job = Job.from_dict(item)
            if job["status"] in ACTIVE_JOB_STATUSES:
                if job["kind"] == JobKind.REVISE:
                    try:
                        pipeline.abort_revision(job, self.root)
                    except OSError:
                        pass
                job.fail_stage("服务重启中断")
                job.update(
                    status=JobStatus.FAILED,
                    step="失败",
                    error=pipeline.error_info("服务重启中断", "点「重试」重新排队", code=ErrorCode.SERVER_RESTARTED),
                )
                _logger.warning(
                    "Marked interrupted job as failed after restart",
                    extra={"job_id": job["id"], "case_id": job["case_id"],
                           "error_code": str(ErrorCode.SERVER_RESTARTED)},
                )
            elif job["status"] == JobStatus.QUEUED:
                self.queue.put(job["id"])
            self.jobs[job["id"]] = job
            job.on_change = self._on_job_change
        self.save()

    def save(self, _job: Job | None = None) -> None:
        with self.lock:
            data = [j.to_dict() for j in self.jobs.values()]
            self.repo.save_all(data)

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def list(self) -> list[dict]:
        with self.lock:
            return [j.to_dict() for j in reversed(self.jobs.values())][:KEEP_JOBS]

    def submit(self, job: Job) -> Job:
        with self.lock:
            job.on_change = self._on_job_change
            self.jobs[job["id"]] = job
            stale = [j for j in self.jobs.values() if j["status"] not in BUSY_JOB_STATUSES]
            while len(self.jobs) > KEEP_JOBS and stale:
                old = stale.pop(0)
                del self.jobs[old["id"]]
                pipeline.release_case(old, self.root)
            self.save()
        self._emit_event(job)
        _logger.info("Submitted job", extra={"job_id": job["id"], "case_id": job["case_id"]})
        self.queue.put(job["id"])
        return job

    def claim(self, job: Job, statuses: Collection[str]) -> bool:
        """独占一个处于 statuses 状态、且没有在上传/运行中的 job。"""
        with self.lock:
            if job["id"] in self.busy or job["status"] not in statuses:
                return False
            self.busy.add(job["id"])
            return True

    def release(self, job: Job) -> None:
        with self.lock:
            self.busy.discard(job["id"])

    def case_active(self, case_id: str) -> bool:
        """该案例正在恢复版本，或有排队 / 运行 / 上传中的任务。"""
        with self.lock:
            return case_id in self.case_busy or any(
                j["case_id"] == case_id and (j["status"] in BUSY_JOB_STATUSES or j["id"] in self.busy)
                for j in self.jobs.values())

    def requeue(self, job: Job, **changes) -> None:
        job.update(status=JobStatus.QUEUED, step="排队中", error=None, progress=None,
                   stages=pipeline.plan_stages(job["analyzer"], job["kind"]), **changes)
        self.queue.put(job["id"])

    def cancel(self, job_id: str) -> bool:
        """触发活跃任务的取消令牌（或取消尚未启动的排队任务），命中时返回 True。"""
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                return False
            token = self._cancels.get(job_id)
            if token is not None:
                token.cancel()
                _logger.info("Cancel signalled for running job", extra={"job_id": job_id, "case_id": job["case_id"]})
                return True
            if job["status"] == JobStatus.QUEUED and job_id not in self.busy:
                job.cancel_stage("任务已取消")
                job.update(
                    status=JobStatus.CANCELLED,
                    step="已取消",
                    progress=None,
                    error=pipeline.error_info("任务已取消", "", code=ErrorCode.JOB_CANCELLED),
                )
                _logger.info("Cancelled queued job", extra={"job_id": job_id, "case_id": job["case_id"]})
                return True
            return False

    def remove(self, job: Job) -> bool:
        """把不在排队 / 运行中的 job 移出列表；案例目录为空时顺手释放序号，有产物则原样保留。"""
        with self.lock:
            if job["id"] in self.busy or job["status"] in BUSY_JOB_STATUSES:
                return False
            del self.jobs[job["id"]]
            job.on_change = None
            pipeline.release_case(job, self.root)
            self.save()
        _logger.info("Removed job", extra={"job_id": job["id"], "case_id": job["case_id"]})
        return True

    def work(self) -> None:
        while True:
            job = self.jobs.get(self.queue.get())
            if job is None or not self.claim(job, (JobStatus.QUEUED,)):
                continue
            token = CancelToken()
            with self.lock:
                self._cancels[job["id"]] = token
            try:
                if _runner_accepts_cancel(self.runner):
                    self.runner(job, self.root, cancel=token)
                else:
                    self.runner(job, self.root)
            finally:
                with self.lock:
                    self._cancels.pop(job["id"], None)
                self.release(job)

    def start(self, workers: int) -> None:
        for _ in range(max(1, workers)):
            threading.Thread(target=self.work, daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    server: Server
    protocol_version = "HTTP/1.1"
    timeout = 120
    _api_version: int = 0

    def log_request(self, code="-", size="-") -> None:
        if str(code).isdigit() and int(code) >= 400:
            super().log_request(code, size)

    def _send(self, code: int, body: bytes = b"", ctype: str | None = None, headers: dict | None = None) -> None:
        try:
            self.send_response(code)
            if ctype:
                self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if body and self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _json(self, code: int, obj: dict) -> None:
        headers = {"Cache-Control": "no-store"}
        if getattr(self, "_api_version", 0) == 1:
            headers["X-API-Version"] = "1"
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8", headers)

    def _fail(
        self,
        status: int,
        message: str,
        *,
        code: ErrorCode | str | None = None,
        hint: str = "",
    ) -> None:
        resolved = str(code if code is not None else _STATUS_ERROR_CODES.get(status, ErrorCode.INTERNAL_ERROR))
        if status >= 500:
            _logger.error("HTTP %d %s: %s", status, self.path, message, extra={"error_code": resolved})
        if getattr(self, "_api_version", 0) == 1:
            payload: dict = {"error": {"code": resolved, "message": message, "hint": hint}}
        else:
            payload = {"error": message, "code": resolved}
            if hint:
                payload["hint"] = hint
        self._json(status, payload)

    def _init_request(self) -> tuple[str, dict[str, str]]:
        url = urlsplit(self.path)
        path, version = _parse_api_path(url.path)
        self._api_version = version
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        return path, query

    def _host_ok(self) -> bool:
        return (self.headers.get("Host") or "").lower() in self.server.allowed_hosts

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        return origin is None or origin.lower() in {f"http://{h}" for h in self.server.allowed_hosts}

    def do_GET(self) -> None:
        path, _ = self._init_request()
        if not self._host_ok():
            return self._fail(403, "Host 不被允许（只接受 localhost / 127.0.0.1）", code=ErrorCode.FORBIDDEN)
        if path == "/":
            return self._send(302, headers={"Location": "/output/index.html"})
        if path == "/favicon.ico":
            return self._send(204)
        if path == "/api/health":
            return self._json(200, health())
        if path == "/api/jobs":
            return self._json(200, {"jobs": self.server.store.list()})
        m = JOB_RE.fullmatch(path)
        if m and not m.group(2):
            job = self.server.store.get(m.group(1))
            return self._json(200, job.to_dict()) if job else self._fail(404, "任务不存在", code=ErrorCode.NOT_FOUND)
        m = CASE_API_RE.fullmatch(path)
        if m and m.group(2) == "revisions":
            case_dir = self._case(m.group(1))
            return self._json(200, {"revisions": revisions.load(case_dir)}) if case_dir else None
        if path.startswith("/api/"):
            return self._fail(404, "接口不存在", code=ErrorCode.NOT_FOUND)
        self._static(path)

    do_HEAD = do_GET

    def do_POST(self) -> None:
        self.close_connection = True
        path, query = self._init_request()
        if not self._host_ok() or not self._origin_ok():
            return self._fail(403, "跨站请求被拒绝", code=ErrorCode.FORBIDDEN)
        if path == "/api/jobs":
            return self._create_job()
        if path == "/api/upload":
            return self._upload_new(query)
        if m := CASE_API_RE.fullmatch(path):
            return self._feedback_file(m.group(1)) if m.group(2) == "feedback-files" else self._create_revision(m.group(1))
        if m := RESTORE_RE.fullmatch(path):
            return self._restore(m.group(1), m.group(2))
        m = JOB_RE.fullmatch(path)
        job = self.server.store.get(m.group(1)) if m and m.group(2) else None
        if not job:
            return self._fail(404, "任务不存在" if m else "接口不存在", code=ErrorCode.NOT_FOUND)
        if m.group(2) == "retry":
            return self._retry(job)
        self._upload_attach(job, query)

    def do_DELETE(self) -> None:
        self.close_connection = True
        path, _ = self._init_request()
        if not self._host_ok() or not self._origin_ok():
            return self._fail(403, "跨站请求被拒绝", code=ErrorCode.FORBIDDEN)
        m = JOB_RE.fullmatch(path)
        if not m or m.group(2):
            return self._fail(404, "接口不存在", code=ErrorCode.NOT_FOUND)
        job = self.server.store.get(m.group(1))
        if not job:
            return self._fail(404, "任务不存在", code=ErrorCode.NOT_FOUND)
        if not self.server.store.remove(job):
            return self._fail(409, "排队或运行中的任务不能移除", code=ErrorCode.CONFLICT)
        self._json(200, {"removed": job["id"]})

    def _length(self, limit: int) -> int | None:
        """读 Content-Length；缺失、非法或超限时直接回错误并返回 None。"""
        raw = self.headers.get("Content-Length")
        if raw is None:
            self._fail(411, "缺少 Content-Length", code=ErrorCode.LENGTH_REQUIRED)
            return None
        try:
            length = int(raw)
        except ValueError:
            length = -1
        if length < 0:
            self._fail(400, "Content-Length 不合法", code=ErrorCode.BAD_REQUEST)
            return None
        if length > limit:
            self._fail(413, f"请求体过大（上限 {limit // 1024 ** 2} MB）", code=ErrorCode.PAYLOAD_TOO_LARGE)
            return None
        return length

    def _read_json(self, err_msg: str) -> dict | None:
        """读取并解析 JSON 对象请求体；非法时回 400 并返回 None。"""
        length = self._length(MAX_JSON)
        if length is None:
            return None
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            body = None
        if not isinstance(body, dict):
            self._fail(400, err_msg, code=ErrorCode.BAD_REQUEST)
            return None
        return body

    def _create_job(self) -> None:
        err_msg = "请求体应为 JSON：{\"input\": 链接或分享文案, \"analyzer\": ..., \"style_hint\": ...}"
        body = self._read_json(err_msg)
        if body is None:
            return
        hint = body.get("style_hint")
        if not isinstance(body.get("input"), str) or not isinstance(hint, (str, type(None))):
            return self._fail(400, err_msg, code=ErrorCode.BAD_REQUEST)
        try:
            job = pipeline.new_job(body["input"], body.get("analyzer") or DEFAULT_ANALYZER, hint)
        except ValueError as exc:
            err_code = ErrorCode.INVALID_URL if "链接" in str(exc) else ErrorCode.BAD_REQUEST
            return self._fail(400, str(exc), code=err_code)
        self._json(201, self.server.store.submit(job).to_dict())

    def _receive(self, dest: Path, length: int) -> None:
        """把原始请求体流式写到 dest（先写 .part，完整收到后再改名）。"""
        part = dest.with_name(dest.name + ".part")
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(part, "wb") as f:
                remaining = length
                while remaining:
                    chunk = self.rfile.read(min(CHUNK, remaining))
                    if not chunk:
                        raise ConnectionError("上传中断")
                    f.write(chunk)
                    remaining -= len(chunk)
            part.replace(dest)
        finally:
            part.unlink(missing_ok=True)

    def _upload_meta(self, query: dict) -> tuple[str, str, int] | None:
        name = upload_name(query.get("filename"))
        ext = Path(name).suffix.lower()
        if ext not in VIDEO_EXTS:
            self._fail(400, f"只支持 {VIDEO_TYPES} 视频文件", code=ErrorCode.INVALID_VIDEO)
            return None
        length = self._length(MAX_UPLOAD)
        if length == 0:
            self._fail(400, "上传的文件是空的", code=ErrorCode.INVALID_VIDEO)
            return None
        return (name, ext, length) if length is not None else None

    def _upload_new(self, query: dict) -> None:
        analyzer = query.get("analyzer") or DEFAULT_ANALYZER
        if analyzer not in ANALYZERS:
            return self._fail(400, f"未知分析方式：{analyzer}", code=ErrorCode.BAD_REQUEST)
        meta = self._upload_meta(query)
        if not meta:
            return
        name, ext, length = meta
        store = self.server.store
        case = pipeline.allocate_case(root=store.root)
        try:
            self._receive(case.video_path(ext), length)
        except OSError as exc:
            pipeline.remove_if_empty(case.case_dir)
            return self._fail(400, f"上传失败：{exc}", code=ErrorCode.BAD_REQUEST)
        job = Job.create(name, analyzer, query.get("style_hint"), origin="upload", case_id=case.case_id)
        job.log_line(f"已上传 {name}（{length / 1024 ** 2:.1f} MB）")
        self._json(201, store.submit(job).to_dict())

    def _upload_attach(self, job: Job, query: dict) -> None:
        meta = self._upload_meta(query)
        if not meta:
            return
        name, ext, length = meta
        store = self.server.store
        if not store.claim(job, (JobStatus.NEEDS_UPLOAD,)):
            return self._fail(409, "只有「待上传」状态的任务可以接视频", code=ErrorCode.CONFLICT)
        try:
            case = Case.parse(job["case_id"], store.root) if job["case_id"] else pipeline.allocate_case(root=store.root)
            case.case_dir.mkdir(parents=True, exist_ok=True)
            self._receive(case.video_path(ext), length)
            job.log_line(f"已上传 {name}（{length / 1024 ** 2:.1f} MB）")
            store.requeue(job, case_id=case.case_id, origin="upload")
        except OSError as exc:
            return self._fail(400, f"上传失败：{exc}", code=ErrorCode.BAD_REQUEST)
        finally:
            store.release(job)
        self._json(200, job.to_dict())

    def _retry(self, job: Job) -> None:
        store = self.server.store
        with store.lock:
            if job["kind"] == JobKind.REVISE and store.case_active(job["case_id"]):
                return self._fail(409, "该案例已有排队或运行中的任务，请等它结束", code=ErrorCode.CASE_BUSY)
            if not store.claim(job, RETRYABLE_JOB_STATUSES):
                return self._fail(409, "只有「失败」「待上传」或「待对话分析」的任务可以重试", code=ErrorCode.CONFLICT)
        try:
            if job["kind"] == JobKind.REVISE:
                revisions.update(store.root / "output" / job["case_id"], job["revision_id"], status="queued", error=None)
            store.requeue(job)
        finally:
            store.release(job)
        self._json(200, job.to_dict())

    def _case(self, case_id: str) -> Path | None:
        """修改意见接口的案例目录；不存在时直接回 404 并返回 None。"""
        try:
            return revisions.case_path(self.server.store.root, unquote(case_id))
        except ValueError as exc:
            self._fail(404, str(exc), code=ErrorCode.NOT_FOUND)
            return None

    def _feedback_file(self, case_id: str) -> None:
        case_dir = self._case(case_id)
        if not case_dir:
            return
        name = upload_name(unquote(self.headers.get("X-Filename") or ""))
        kind = revisions.file_kind(name)
        if not kind:
            return self._fail(400, f"只支持 {FEEDBACK_TYPES}", code=ErrorCode.INVALID_ATTACHMENT)
        length = self._length(kind[1] * 1024 ** 2)
        if length is None:
            return
        if length == 0:
            return self._fail(400, "上传的文件是空的", code=ErrorCode.INVALID_ATTACHMENT)
        dest = revisions.feedback_dest(case_dir, name)
        try:
            self._receive(dest, length)
            with open(dest, "rb") as f:
                head = f.read(16)
        except OSError as exc:
            return self._fail(400, f"上传失败：{exc}", code=ErrorCode.INVALID_ATTACHMENT)
        if not revisions.sniff(head, kind[0]):
            dest.unlink(missing_ok=True)
            return self._fail(400, f"文件内容不是有效的{'图片' if kind[0] == 'image' else '视频'}",
                              code=ErrorCode.INVALID_ATTACHMENT)
        self._json(201, {"file": dest.relative_to(case_dir).as_posix(), "kind": kind[0], "bytes": length})

    def _create_revision(self, case_id: str) -> None:
        case_dir = self._case(case_id)
        if not case_dir:
            return
        body = self._read_json("请求体应为 JSON：{\"text\": 修改意见, \"targets\": [...], \"files\": [...]}")
        if body is None:
            return
        store = self.server.store
        with store.lock:
            if store.case_active(case_dir.name):
                return self._fail(409, "该案例已有排队或运行中的任务，请等它结束", code=ErrorCode.CASE_BUSY)
            try:
                job, record = pipeline.new_revision(case_dir.name, body.get("text"), body.get("targets"),
                                                    body.get("files"), store.root)
            except ValueError as exc:
                return self._fail(400, str(exc), code=ErrorCode.BAD_REQUEST)
            store.submit(job)
        self._json(202, {"job": job.to_dict(), "revision": record})

    def _restore(self, case_id: str, rev_id: str) -> None:
        case_dir = self._case(case_id)
        if not case_dir:
            return
        store = self.server.store
        with store.lock:
            if store.case_active(case_dir.name):
                return self._fail(409, "该案例已有排队或运行中的任务，请等它结束", code=ErrorCode.CASE_BUSY)
            store.case_busy.add(case_dir.name)
        try:
            record = pipeline.restore_revision(case_dir.name, rev_id, store.root)
        except LookupError as exc:
            return self._fail(404, str(exc), code=ErrorCode.REVISION_NOT_FOUND)
        except ValueError as exc:
            return self._fail(400, str(exc), code=ErrorCode.REVISION_NO_SNAPSHOT)
        except (RuntimeError, OSError) as exc:
            return self._fail(500, str(exc), code=ErrorCode.REPORT_FAILED)
        finally:
            with store.lock:
                store.case_busy.discard(case_dir.name)
        _logger.info("Restored revision %s", rev_id, extra={"case_id": case_dir.name})
        self._json(200, {"revision": record})

    def _static(self, raw_path: str) -> None:
        try:
            rel = unquote(raw_path, errors="strict").lstrip("/")
        except UnicodeDecodeError:
            return self._fail(404, "文件不存在")
        parts = rel.split("/")
        hidden = any(p in ("", ".", "..") or p.startswith(".") for p in parts[1:])
        if parts[0] not in STATIC_ROOTS or hidden or "\x00" in rel or "\\" in rel:
            return self._fail(404, "文件不存在")
        root = self.server.store.root
        target = (root / rel).resolve()
        if not target.is_relative_to((root / parts[0]).resolve()) or not target.is_file():
            return self._fail(404, "文件不存在")
        self._send_file(target)

    def _send_file(self, path: Path) -> None:
        size = path.stat().st_size
        headers = {"Accept-Ranges": "bytes"}
        if path.suffix.lower() in NO_CACHE:
            headers["Cache-Control"] = "no-cache"
        start, end, code = 0, size - 1, 200
        if self.headers.get("Range"):
            span = parse_range(self.headers["Range"], size)
            if span is None:
                return self._send(416, headers={"Content-Range": f"bytes */{size}"})
            (start, end), code = span, 206
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        try:
            self.send_response(code)
            self.send_header("Content-Type", MIME.get(path.suffix.lower(), "application/octet-stream"))
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("X-Content-Type-Options", "nosniff")
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            if self.command == "HEAD":
                return
            with open(path, "rb") as f:
                f.seek(start)
                remaining = end - start + 1
                while remaining > 0 and (chunk := f.read(min(CHUNK, remaining))):
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], store: JobStore):
        super().__init__(address, Handler)
        self.store = store
        port = self.server_address[1]
        names = {"localhost", "127.0.0.1"} | ({address[0].lower()} if address[0] not in ("", "0.0.0.0") else set())
        self.allowed_hosts = {f"{n}:{port}" for n in names} | (names if port == 80 else set())


def main() -> int:
    p = argparse.ArgumentParser(description="视频案例分析本地服务：链接/上传 → 下载 → 分析 → 报告")
    p.add_argument("--host", default="127.0.0.1", help="绑定地址（默认只绑本机 127.0.0.1）")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--workers", type=int, default=1, help="并行分析的任务数（默认 1，LLM 分析较重）")
    p.add_argument("--open", action="store_true", help="启动后用浏览器打开工作台")
    args = p.parse_args()
    if args.port and port_taken(args.host, args.port):
        print(f"❌ 端口 {args.port} 已被其他进程占用（可能是通配地址 *:{args.port}），请换一个：--port <其他端口>",
              file=sys.stderr)
        return 1
    pipeline.load_env()
    configure_logging()
    if not (PROJECT_ROOT / "output" / "index.html").exists():
        pipeline.build_index(PROJECT_ROOT / "output")
    store = JobStore(PROJECT_ROOT)
    store.start(args.workers)
    httpd = Server((args.host, args.port), store)
    shown = "127.0.0.1" if args.host in ("", "0.0.0.0") else args.host
    url = f"http://{shown}:{httpd.server_address[1]}/"
    print(f"🚀 服务已启动：{url}（Ctrl+C 退出）", flush=True)
    _logger.info("Server listening on %s (workers=%d)", url, args.workers)
    if args.host not in ("127.0.0.1", "localhost"):
        print("⚠️ 已绑定非本机地址；浏览器仍需通过 localhost / 127.0.0.1 或该地址访问")
    if args.open:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
