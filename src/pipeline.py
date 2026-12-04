#!/usr/bin/env python3
"""
pipeline.py

链接 / 分享文案 / 本地视频 → 下载 → 分析 → report.html → 刷新 output/index.html。
CLI 与 server.py 共用同一套 job 状态机。
job.kind 为 revise 时是「修改意见 → 二次优化」：快照 → agent 按意见最小改动 → 重出报告（revisions.py 管版本记录）。

案例约定（report_builder.guess_video 依赖）：
  视频  downloads/<MMDD>/<n>.mp4
  案例  output/<MMDD>_<NNN>

用法：
  python src/pipeline.py "<链接|分享文案|本地视频路径>" [--analyzer agent|gemini|frames]
                         [--style-hint ...] [--cookies-browser chrome]

默认 agent：下载 + 抽帧后自动调用 agy（Gemini，直接看视频含音轨；备用 codex exec → claude -p，均用订阅额度）
按 SKILL.md 路径 C 手写 analysis.json 与 prompts.md，再出报告；CLI 都不可用或失败时停在 ready_for_agent，
把指令复制到对话里继续。顺序、超时与模型见 agent_runner.py（VCA_AGENT_CLIS / VCA_AGENT_TIMEOUT / VCA_AGY_MODEL）。
gemini / frames 为备用，消耗 API 额度。
退出码：0 完成（含停在 ready_for_agent）；2 自动下载失败，需手动下载后用本地路径重跑；1 其他失败。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import agent_runner
import revisions
from config import (
    AppConfig,
    PROJECT_ROOT,
    SECRET_ENV_KEYS,
    SRC_DIR,
    TZ,
    VIDEO_EXTS,
    load_config,
    load_env,
    now_iso,
    redact_secrets,
    write_json_atomic,
)
from domain import (
    ACTIVE_JOB_STATUSES,
    CancelToken,
    ErrorCode,
    JobKind,
    JobStatus,
    StageStatus,
)
from logging_setup import get_logger
from report_builder import build_index
from telemetry import TelemetrySink, UsageEvent, default_sink
from video_downloader import DownloadError, detect_platform, download_video, extract_url

DEFAULT_ANALYZER = "agent"
ACTIVE = ACTIVE_JOB_STATUSES
LOG_LINES = 200
ANALYZE_TIMEOUT = 3600
SECRET_ENV = SECRET_ENV_KEYS
REVISE_STAGES = (("prepare", "准备修改"), ("revise", "按意见修改"), ("report", "生成报告"))
FETCH_NOTES = {"yt-dlp": "yt-dlp 下载", "douyin-browser": "无头浏览器下载", "local": "本地视频", "upload": "上传的视频"}
PROGRESS_RE = re.compile(r"下载进度 (\d+(?:\.\d+)?)%")
CHECKS_RE = re.compile(r"checks: (\d+ pass · \d+ warn · \d+ fail · \d+ skipped)")
ATTACHMENT_FRAMES = 4

_alloc_lock = threading.Lock()
_logger = get_logger("pipeline")


class _TranscodeError(RuntimeError):
    code = ErrorCode.TRANSCODE_FAILED


def redact(text: str) -> str:
    return redact_secrets(text)


def error_info(
    reason: str,
    hint: str = "",
    detail: str = "",
    *,
    code: ErrorCode | str = ErrorCode.INTERNAL_ERROR,
) -> dict:
    return {"code": str(code), "reason": reason, "hint": hint, "detail": redact(detail)[-2000:]}


def _is_cancelled(cancel: CancelToken | None) -> bool:
    return cancel is not None and cancel.is_cancelled


def plan_stages(analyzer: str | None, kind: str = JobKind.ANALYZE) -> list[dict]:
    """job 的阶段清单，status 取 pending | running | done | failed | skipped | cancelled。"""
    if kind == JobKind.REVISE:
        plan = REVISE_STAGES
    else:
        spec = ANALYZER_REGISTRY.get(analyzer or DEFAULT_ANALYZER) or ANALYZER_REGISTRY[DEFAULT_ANALYZER]
        plan = spec.stages
    return [{"key": key, "label": label, "status": StageStatus.PENDING.value, "started_at": None, "ended_at": None, "note": None}
            for key, label in plan]


def legacy_stages(data: dict) -> list[dict]:
    """旧版 .jobs.json 没有 stages：按最终状态粗略补齐，推断不出的阶段保持 pending。"""
    stages = plan_stages(data.get("analyzer"))
    status = data.get("status")
    for stage in stages[:{JobStatus.DONE: len(stages), JobStatus.READY_FOR_AGENT: 2}.get(status, 0)]:
        stage["status"] = StageStatus.DONE.value
    if status == JobStatus.READY_FOR_AGENT and len(stages) > 2:
        stages[2]["status"] = StageStatus.FAILED.value if data.get("error") else StageStatus.SKIPPED.value
    elif status == JobStatus.NEEDS_UPLOAD:
        stages[0]["status"] = StageStatus.FAILED.value
    return stages


@dataclass(frozen=True)
class Case:
    root: Path
    day: str
    seq: int

    @classmethod
    def parse(cls, case_id: str, root: Path = PROJECT_ROOT) -> Case:
        day, seq = case_id.split("_")[:2]
        return cls(root, day, int(seq))

    @property
    def case_id(self) -> str:
        return f"{self.day}_{self.seq:03d}"

    @property
    def case_dir(self) -> Path:
        return self.root / "output" / self.case_id

    @property
    def video_dir(self) -> Path:
        return self.root / "downloads" / self.day

    def video_path(self, ext: str = ".mp4") -> Path:
        return self.video_dir / f"{self.seq}{ext}"


def allocate_case(day: str | None = None, root: Path = PROJECT_ROOT) -> Case:
    """取 downloads/<day>/<n>.* 与 output/<day>_<NNN>* 中的最大序号 +1，并立即建出案例目录占位。"""
    day = day or datetime.now(TZ).strftime("%m%d")
    case_re = re.compile(rf"{day}_([0-9]+)")
    with _alloc_lock:
        seqs = [0]
        video_dir = root / "downloads" / day
        if video_dir.is_dir():
            seqs += [int(p.stem) for p in video_dir.iterdir() if re.fullmatch(r"[0-9]+", p.stem)]
        output = root / "output"
        if output.is_dir():
            seqs += [int(m.group(1)) for p in output.iterdir() if (m := case_re.match(p.name))]
        seq = max(seqs) + 1
        while True:
            case = Case(root, day, seq)
            try:
                case.case_dir.mkdir(parents=True)
                return case
            except FileExistsError:
                seq += 1


def remove_if_empty(path: Path) -> bool:
    """目录为空（或已不存在）时删掉并返回 True。"""
    try:
        path.rmdir()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def probe_video(path: Path) -> float | None:
    """确认文件含视频流并返回时长（未知为 0.0）；不是可识别的视频时返回 None。"""
    try:
        done = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:format=duration",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=30,
        )
        info = json.loads(done.stdout or "{}")
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return None
    if not any(s.get("codec_type") == "video" for s in info.get("streams") or []):
        return None
    try:
        return round(float((info.get("format") or {}).get("duration") or 0), 2)
    except ValueError:
        return 0.0


def frames_for(duration: float | None) -> int:
    if duration and duration <= 10:
        return 8
    if duration and duration <= 30:
        return 12
    return 16


class Job:
    """一次「链接/上传 → 报告」任务。to_dict() 即 /api/jobs 的返回形状；线程安全。"""

    def __init__(self, data: dict, log: list[str] | tuple = ()):
        self._data = data
        self._log: deque[str] = deque(log, maxlen=LOG_LINES)
        self._lock = threading.Lock()
        self.on_change = None
        self.on_log = None

    @classmethod
    def create(cls, input_text: str, analyzer: str = DEFAULT_ANALYZER, style_hint: str | None = None, *,
               origin: str, url: str | None = None, platform: str | None = None,
               case_id: str | None = None, kind: str = JobKind.ANALYZE, revision_id: str | None = None) -> Job:
        ts = now_iso()
        kind_str = str(kind)
        return cls({
            "id": secrets.token_hex(6), "case_id": case_id, "input": input_text, "url": url,
            "platform": platform, "analyzer": analyzer, "style_hint": (style_hint or "").strip() or None,
            "origin": origin, "status": JobStatus.QUEUED.value, "step": "排队中", "error": None,
            "created_at": ts, "updated_at": ts, "video": None, "report": None, "next": None,
            "agent_cli": None, "progress": None, "stages": plan_stages(analyzer, kind_str),
            "kind": kind_str, "revision_id": revision_id,
        })

    @classmethod
    def from_dict(cls, data: dict) -> Job:
        data = dict(data)
        for key in ("agent_cli", "progress", "revision_id"):
            data.setdefault(key, None)
        data.setdefault("kind", JobKind.ANALYZE.value)
        if not isinstance(data.get("stages"), list):
            data["stages"] = legacy_stages(data)
        return cls(data, data.pop("log", None) or ())

    def __getitem__(self, key: str):
        with self._lock:
            return self._data[key]

    def update(self, **changes) -> None:
        with self._lock:
            self._data.update(changes, updated_at=now_iso())
        if self.on_change:
            self.on_change(self)

    def set_stage(self, key: str, status: str | None = None, note: str | None = None,
                  attempts: list[dict] | None = None) -> None:
        """更新一个阶段：进入 running 记开始时间，done / failed / skipped / cancelled 记结束时间；None 的参数保持不变。"""
        ts = now_iso()
        status_val = str(status) if status is not None else None
        with self._lock:
            stages = [dict(s) for s in self._data["stages"]]
            for stage in stages:
                if stage["key"] != key:
                    continue
                if status_val == StageStatus.RUNNING and stage["status"] != StageStatus.RUNNING:
                    stage.update(started_at=ts, ended_at=None)
                elif status_val in (StageStatus.DONE, StageStatus.FAILED, StageStatus.SKIPPED, StageStatus.CANCELLED):
                    stage["ended_at"] = ts
                stage.update({k: v for k, v in (("status", status_val), ("note", note), ("attempts", attempts))
                              if v is not None})
            self._data.update(stages=stages, updated_at=ts)
        if self.on_change:
            self.on_change(self)

    def fail_stage(self, note: str | None = None) -> None:
        """把进行中的阶段（没有时取第一个未开始的阶段）标成 failed。"""
        with self._lock:
            stages = self._data["stages"]
            stage = next((s for s in stages if s["status"] == StageStatus.RUNNING), None) or next(
                (s for s in stages if s["status"] == StageStatus.PENDING), None)
        if stage:
            self.set_stage(stage["key"], StageStatus.FAILED, note)

    def cancel_stage(self, note: str | None = None) -> None:
        """把进行中的阶段（没有时取第一个未开始的阶段）标成 cancelled。"""
        with self._lock:
            stages = self._data["stages"]
            stage = next((s for s in stages if s["status"] == StageStatus.RUNNING), None) or next(
                (s for s in stages if s["status"] == StageStatus.PENDING), None)
        if stage:
            self.set_stage(stage["key"], StageStatus.CANCELLED, note)

    def log_line(self, line: str) -> None:
        line = redact(line.rstrip("\n").split("\r")[-1])
        if not line.strip():
            return
        with self._lock:
            self._log.append(line)
        if self.on_log:
            self.on_log(line)

    def tail(self, n: int) -> list[str]:
        with self._lock:
            return list(self._log)[-n:]

    def to_dict(self) -> dict:
        with self._lock:
            return {**self._data, "log": list(self._log)}


def _is_local_file(text: str) -> bool:
    try:
        return "\n" not in text and Path(text).expanduser().is_file()
    except (OSError, ValueError):
        return False


def new_job(text: str, analyzer: str = DEFAULT_ANALYZER, style_hint: str | None = None, *,
            allow_local: bool = False) -> Job:
    """链接 / 分享文案（allow_local 时也接受本地视频路径）→ 待运行的 Job；输入不合法时抛 ValueError。"""
    if analyzer not in ANALYZERS:
        raise ValueError(f"未知分析方式：{analyzer}（可选 {' / '.join(ANALYZERS)}）")
    text = (text or "").strip()
    if allow_local and _is_local_file(text):
        path = Path(text).expanduser().resolve()
        if path.suffix.lower() not in VIDEO_EXTS:
            raise ValueError(f"只支持 {' / '.join(e[1:] for e in VIDEO_EXTS)} 视频：{path.name}")
        return Job.create(str(path), analyzer, style_hint, origin="upload")
    url = extract_url(text)
    if not url:
        raise ValueError("没有识别到视频链接，请粘贴完整链接或整段分享文案")
    return Job.create(text, analyzer, style_hint, origin="download", url=url, platform=detect_platform(url))


def _set(job: Job, status: str, step: str, **changes) -> None:
    job.update(status=str(status), step=step, **changes)
    job.log_line(f"▶ {step}")


def _cancel_job(job: Job, detail: str = "") -> None:
    job.cancel_stage("任务已取消")
    _set(
        job,
        JobStatus.CANCELLED,
        "已取消",
        agent_cli=None,
        progress=None,
        error=error_info("任务已取消", "", detail, code=ErrorCode.JOB_CANCELLED),
    )
    _logger.info(
        "Job cancelled",
        extra={"job_id": job["id"], "case_id": job["case_id"], "error_code": str(ErrorCode.JOB_CANCELLED)},
    )


def _emit_usage(
    sink: TelemetrySink,
    *,
    workspace_id: str,
    job: Job,
    provider: str,
    model: str | None,
    status: str,
    duration_ms: int,
    tokens: dict | None = None,
    error_code: ErrorCode | str | None = None,
) -> None:
    sink.emit(UsageEvent(
        ts=now_iso(),
        workspace_id=workspace_id,
        job_id=job["id"],
        case_id=job["case_id"],
        kind=str(job["kind"]),
        analyzer=str(job["analyzer"]),
        provider=provider,
        model=model,
        status=status,
        duration_ms=max(0, int(duration_ms)),
        tokens=tokens,
        error_code=str(error_code) if error_code is not None else None,
    ))


def _find_video(case: Case) -> Path | None:
    return next((p for ext in VIDEO_EXTS if (p := case.video_path(ext)).is_file()), None)


def ingest_video(src: Path, case: Case, keep_src: bool = False) -> Path:
    """把视频规整为 downloads/<day>/<n>.mp4：mp4 直接复制/移动，其他容器先 remux，失败再转码。"""
    dest = case.video_path()
    if src.resolve() == dest.resolve():
        return dest
    case.video_dir.mkdir(parents=True, exist_ok=True)
    if src.suffix.lower() == ".mp4":
        (shutil.copy2 if keep_src else shutil.move)(src, dest)
        return dest
    part = case.video_dir / f"{case.seq}.part.mp4"
    stderr = ""
    for codec in (["-c", "copy"],
                  ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac"]):
        done = subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(src), *codec,
             "-movflags", "+faststart", str(part)],
            capture_output=True, text=True, timeout=1800,
        )
        if done.returncode == 0:
            part.replace(dest)
            if not keep_src:
                src.unlink(missing_ok=True)
            return dest
        stderr = done.stderr
    part.unlink(missing_ok=True)
    raise _TranscodeError(f"ffmpeg 转 mp4 失败：{stderr[-800:]}")


def _download_log(job: Job):
    """下载器日志照常写进 job，同时把「下载进度 N%」解析成 job.progress；换无头浏览器兜底时进度清零。"""
    def log(line: str) -> None:
        job.log_line(line)
        if m := PROGRESS_RE.search(line):
            job.update(progress=min(100.0, float(m.group(1))))
        elif "尝试 douyin-browser" in line:
            job.update(progress=None)
            job.set_stage("fetch", note="yt-dlp 失败，改用无头浏览器")
    return log


def _acquire(job: Job, case: Case, cookies_browser: str | None, *, cancel: CancelToken | None = None) -> Path | None:
    """取得 downloads/<day>/<n>.mp4 并写 source.json；需要用户上传时返回 None。"""
    if _is_cancelled(cancel):
        _cancel_job(job)
        return None
    found = _find_video(case)
    source = case.case_dir / "source.json"
    if found and found.suffix == ".mp4" and source.exists():
        job.set_stage("fetch", StageStatus.SKIPPED, "沿用已取得的视频")
        return found
    meta = {"url": job["url"], "platform": job["platform"], "title": None, "uploader": None,
            "duration": None, "strategy": "upload"}
    keep_src = False
    cfg = load_config(root=case.root)
    if found:
        _set(job, JobStatus.DOWNLOADING, "导入上传的视频")
        job.set_stage("fetch", StageStatus.RUNNING, "导入上传的视频")
        src = found
    elif job["origin"] == "download":
        if not cfg.download.enabled:
            job.set_stage("fetch", StageStatus.FAILED, "已禁用自动下载")
            _set(
                job,
                JobStatus.NEEDS_UPLOAD,
                "等待手动上传视频",
                progress=None,
                error=error_info("已禁用自动下载", "请手动下载视频后上传", code=ErrorCode.DOWNLOAD_DISABLED),
            )
            _logger.warning(
                "Automatic download disabled by configuration",
                extra={"job_id": job["id"], "case_id": case.case_id, "stage": "fetch",
                       "error_code": str(ErrorCode.DOWNLOAD_DISABLED)},
            )
            return None
        _set(job, JobStatus.DOWNLOADING, "下载视频")
        job.set_stage("fetch", StageStatus.RUNNING, "下载中")
        try:
            dl_kwargs = {"cookies_browser": cookies_browser, "log": _download_log(job)}
            if cancel is not None:
                dl_kwargs["cancel"] = cancel
            result = download_video(job["input"], str(case.video_dir), str(case.seq), **dl_kwargs)
        except DownloadError as exc:
            if exc.code == ErrorCode.JOB_CANCELLED or _is_cancelled(cancel):
                _cancel_job(job, exc.detail)
                return None
            job.set_stage("fetch", StageStatus.FAILED, exc.reason)
            _set(job, JobStatus.NEEDS_UPLOAD, "等待手动上传视频", platform=exc.platform or job["platform"],
                 progress=None, error=error_info(exc.reason, exc.hint, exc.detail, code=exc.code))
            _logger.warning(
                "Download failed: %s",
                exc.reason,
                extra={"job_id": job["id"], "case_id": case.case_id, "stage": "fetch", "error_code": str(exc.code)},
            )
            return None
        meta.update(url=result.url, platform=result.platform, title=result.title,
                    uploader=result.uploader, duration=result.duration, strategy=result.strategy)
        job.update(url=result.url, platform=result.platform)
        src = Path(result.path)
    else:
        _set(job, JobStatus.DOWNLOADING, "导入本地视频")
        job.set_stage("fetch", StageStatus.RUNNING, "导入本地视频")
        src, keep_src = Path(job["input"]), True
        meta["strategy"] = "local"

    if _is_cancelled(cancel):
        _cancel_job(job)
        return None
    duration = probe_video(src)
    if duration is None:
        reason = "文件无法识别为视频"
        job.set_stage("fetch", StageStatus.FAILED, reason)
        if keep_src:
            _set(job, JobStatus.FAILED, "失败", error=error_info(
                reason, "确认是完整的 mp4 / mov / webm / mkv / m4v 视频", str(src), code=ErrorCode.INVALID_VIDEO))
        else:
            src.unlink(missing_ok=True)
            _set(job, JobStatus.NEEDS_UPLOAD, "等待手动上传视频",
                 error=error_info(reason, "请重新上传完整的 mp4 / mov / webm / mkv / m4v 视频", code=ErrorCode.INVALID_VIDEO))
        _logger.warning(
            "Invalid video file",
            extra={"job_id": job["id"], "case_id": case.case_id, "stage": "fetch",
                   "error_code": str(ErrorCode.INVALID_VIDEO)},
        )
        return None
    video = ingest_video(src, case, keep_src)
    rel = video.relative_to(case.root).as_posix()
    write_json_atomic(source, {
        "schema": 1,
        "workspace_id": cfg.runtime.workspace_id,
        "input": job["input"],
        "url": meta["url"],
        "platform": meta["platform"],
        "title": meta["title"] or (None if meta["url"] else Path(job["input"]).stem),
        "uploader": meta["uploader"],
        "duration": duration or meta["duration"],
        "strategy": meta["strategy"],
        "origin": job["origin"],
        "video": rel,
        "created_at": now_iso(),
    })
    job.update(video=rel, progress=None)
    job.set_stage("fetch", StageStatus.DONE, FETCH_NOTES.get(meta["strategy"], meta["strategy"]))
    return video


def run_src(args: list[str], log, timeout: int = ANALYZE_TIMEOUT, *, cancel: CancelToken | None = None) -> int | None:
    """在 src/ 下运行脚本，逐行交给 log；返回退出码，超时返回 None。"""
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
    if cancel is not None:
        return agent_runner.stream([sys.executable, *args], cwd=SRC_DIR, log=log, timeout=timeout, env=env, cancel=cancel)
    return agent_runner.stream([sys.executable, *args], cwd=SRC_DIR, log=log, timeout=timeout, env=env)


def run_script(job: Job, args: list[str], timeout: int = ANALYZE_TIMEOUT, *, cancel: CancelToken | None = None) -> int | None:
    if cancel is not None:
        return run_src(args, job.log_line, timeout, cancel=cancel)
    return run_src(args, job.log_line, timeout)


def _fail_analysis(job: Job, reason: str, *, code: ErrorCode | str = ErrorCode.ANALYZE_FAILED) -> None:
    job.fail_stage(reason)
    _set(job, JobStatus.FAILED, "失败", error=error_info(
        reason, "查看日志修复后点「重试」，会直接从分析步骤继续，不再重新下载", "\n".join(job.tail(30)), code=code))
    _logger.warning(
        "Analysis failed: %s",
        reason,
        extra={"job_id": job["id"], "case_id": job["case_id"], "error_code": str(code)},
    )


def _agent_hooks(
    job: Job,
    attempts: list[dict],
    stage: str = "agent",
    doing: str = "分析中",
    *,
    telemetry: TelemetrySink | None = None,
    workspace_id: str = "local",
    agy_model: str | None = None,
):
    """run_agents 的 on_start / on_attempt：把每个 CLI 的尝试实时写进 stage 阶段（自动分析 / 按意见修改）。"""
    def started(name: str) -> None:
        label = agent_runner.CLI_LABELS[name]
        attempts.append({"cli": name, "status": "running", "seconds": None, "reason": None, "started_at": now_iso()})
        job.set_stage(stage, StageStatus.RUNNING, f"{label} {doing}", attempts=list(attempts))
        _set(job, JobStatus.AGENT_RUNNING, f"{label} {doing}", agent_cli=name)

    def ended(attempt: dict) -> None:
        last = attempts[-1] if attempts else None
        if last and last["cli"] == attempt["cli"] and last["status"] == "running":
            attempts[-1] = {**last, **attempt}
        else:
            attempts.append(attempt)
        job.set_stage(stage, attempts=list(attempts))
        if telemetry is not None:
            status = attempt.get("status", "failed")
            error_code: ErrorCode | None
            if status in ("ok", "skipped"):
                error_code = None
            elif status == "cancelled":
                error_code = ErrorCode.JOB_CANCELLED
            else:
                error_code = ErrorCode.REVISION_FAILED if job["kind"] == JobKind.REVISE else ErrorCode.AGENT_FAILED
            duration_ms = int(round((attempt.get("seconds") or 0) * 1000))
            _emit_usage(
                telemetry,
                workspace_id=workspace_id,
                job=job,
                provider=attempt["cli"],
                model=agy_model if attempt["cli"] == "agy" else None,
                status=status,
                duration_ms=duration_ms,
                tokens=attempt.get("usage"),
                error_code=error_code,
            )

    return started, ended


def _run_agent(
    job: Job,
    case: Case,
    video: Path,
    *,
    cancel: CancelToken | None = None,
    telemetry: TelemetrySink | None = None,
) -> None:
    """自动调用 agy / codex / claude 写 analysis.json + prompts.md；全部失败时停在 ready_for_agent 等对话接手。"""
    if _is_cancelled(cancel):
        _cancel_job(job)
        return
    rel_video = video.relative_to(case.root).as_posix()
    cfg = load_config(root=case.root)
    sink = telemetry if telemetry is not None else default_sink(case.root)
    if agent_runner.check_outputs(case.case_dir):
        attempts: list[dict] = []
        started, ended = _agent_hooks(
            job,
            attempts,
            telemetry=sink,
            workspace_id=cfg.runtime.workspace_id,
            agy_model=cfg.agent.agy_model,
        )
        agent_kwargs: dict = {"on_start": started, "on_attempt": ended}
        if cancel is not None:
            agent_kwargs["cancel"] = cancel
        result = agent_runner.run_agents(
            case.root, case.case_dir, video, job["style_hint"], job.log_line, **agent_kwargs)
        if result.cancelled or _is_cancelled(cancel):
            _cancel_job(job, "\n".join(result.failures))
            return
        if not result.ok:
            if agent_runner.cli_order():
                tried = "、".join(dict.fromkeys(agent_runner.CLI_LABELS[a["cli"]] for a in attempts))
                job.set_stage("agent", StageStatus.FAILED, f"{tried} 均未成功" if tried else "自动分析未成功", attempts=list(attempts))
            else:
                job.set_stage("agent", StageStatus.SKIPPED, "未开启自动分析，转对话分析")
            hint = f"；风格提示：{job['style_hint']}" if job["style_hint"] else ""
            _set(job, JobStatus.READY_FOR_AGENT, "等待对话内 Agent 分析", agent_cli=None,
                 error=error_info(
                     "自动分析未成功", "复制指令到 Codex / Claude Code 对话里继续，或点「重试自动分析」",
                     "\n".join(result.failures), code=ErrorCode.AGENT_FAILED) if agent_runner.cli_order() else None,
                 next=f"按 SKILL.md 路径 C 分析 output/{case.case_id}：原视频 {rel_video}，"
                      f"帧在 output/{case.case_id}/frames/{hint}")
            return
        job.set_stage("agent", StageStatus.DONE, f"{agent_runner.CLI_LABELS[result.cli]} 完成")
    else:
        job.log_line("analysis.json 与 prompts.md 已就绪，跳过自动分析")
        job.set_stage("agent", StageStatus.SKIPPED, "analysis.json 与 prompts.md 已就绪")
    if _is_cancelled(cancel):
        _cancel_job(job)
        return
    _set(job, JobStatus.ANALYZING, "生成报告并对账")
    job.set_stage("report", StageStatus.RUNNING, "生成报告并对账")
    report_kwargs: dict = {"job": job}
    if cancel is not None:
        report_kwargs["cancel"] = cancel
    code, checks = build_case_report(case.case_dir, video, job.log_line, **report_kwargs)
    if _is_cancelled(cancel):
        _cancel_job(job)
        return
    if code != 0:
        _fail_analysis(
            job,
            "报告生成超时" if code is None else f"报告生成失败（退出码 {code}）",
            code=ErrorCode.ANALYZE_TIMEOUT if code is None else ErrorCode.REPORT_FAILED,
        )
        return
    job.set_stage("report", StageStatus.DONE, checks or "report.html")
    who = agent_runner.CLI_LABELS.get(job["agent_cli"])
    _set(job, JobStatus.DONE, f"完成（{who} 分析）" if who else "完成",
         report=f"/output/{case.case_id}/report.html")
    _logger.info("Job done", extra={"job_id": job["id"], "case_id": case.case_id, "provider": job["agent_cli"]})


def _run_agent_analyzer(
    job: Job,
    case: Case,
    video: Path,
    cancel: CancelToken | None,
    telemetry: TelemetrySink,
) -> None:
    if _is_cancelled(cancel):
        _cancel_job(job)
        return
    produced = case.case_dir / "frames"
    if any(produced.glob("frame_*.jpg")):
        job.log_line("关键帧已存在，跳过抽帧")
        job.set_stage("frames", StageStatus.SKIPPED, "关键帧已存在")
        code, stage = 0, None
    else:
        stage = "frames"
        _set(job, JobStatus.ANALYZING, ANALYZER_REGISTRY["agent"].step_label)
        job.set_stage("frames", StageStatus.RUNNING, "抽取关键帧")
        frame_args = ["frame_analyzer.py", str(video), "--out-dir", str(produced),
                      "--max-frames", str(frames_for(probe_video(video)))]
        code = run_script(job, frame_args, cancel=cancel) if cancel is not None else run_script(job, frame_args)
    if _is_cancelled(cancel):
        _cancel_job(job)
        return
    if code != 0 or not produced.exists():
        _fail_analysis(
            job,
            "分析超时" if code is None else f"分析失败（退出码 {code}）" if code else f"分析结束但没有生成 {produced.name}",
            code=ErrorCode.ANALYZE_TIMEOUT if code is None else ErrorCode.ANALYZE_FAILED,
        )
        return
    if stage:
        job.set_stage(stage, StageStatus.DONE, f"{len(list(produced.glob('frame_*.jpg')))} 帧")
    try:
        build_index(case.root / "output")
    except Exception as exc:  # noqa: BLE001
        job.log_line(f"⚠️ 刷新 output/index.html 失败：{exc}")
    _run_agent(job, case, video, cancel=cancel, telemetry=telemetry)


def _run_script_analyzer(
    job: Job,
    case: Case,
    video: Path,
    cancel: CancelToken | None,
    telemetry: TelemetrySink,
) -> None:
    if _is_cancelled(cancel):
        _cancel_job(job)
        return
    analyzer = job["analyzer"]
    spec = ANALYZER_REGISTRY[analyzer]
    cfg = load_config(root=case.root)
    _set(job, JobStatus.ANALYZING, spec.step_label)
    job.set_stage("analyze", StageStatus.RUNNING, "生成 prompts 与报告")
    produced = case.case_dir / "analysis.json"
    args = ["gemini_video_case_analyzer.py", str(video), "--analyzer", analyzer,
            "--output-dir", str(case.case_dir)]
    if job["style_hint"]:
        args += ["--style-hint", job["style_hint"]]
    started = time.monotonic()
    code = run_script(job, args, cancel=cancel) if cancel is not None else run_script(job, args)
    duration_ms = int(round((time.monotonic() - started) * 1000))
    provider = "gemini" if analyzer == "gemini" else "zenmux"
    model = "gemini-2.5-flash" if analyzer == "gemini" else cfg.model_api.vision_model
    if _is_cancelled(cancel):
        _emit_usage(
            telemetry,
            workspace_id=cfg.runtime.workspace_id,
            job=job,
            provider=provider,
            model=model,
            status="cancelled",
            duration_ms=duration_ms,
            error_code=ErrorCode.JOB_CANCELLED,
        )
        _cancel_job(job)
        return
    if code != 0 or not produced.exists():
        err_code = ErrorCode.ANALYZE_TIMEOUT if code is None else ErrorCode.ANALYZE_FAILED
        _emit_usage(
            telemetry,
            workspace_id=cfg.runtime.workspace_id,
            job=job,
            provider=provider,
            model=model,
            status="failed",
            duration_ms=duration_ms,
            error_code=err_code,
        )
        _fail_analysis(
            job,
            "分析超时" if code is None else f"分析失败（退出码 {code}）" if code else f"分析结束但没有生成 {produced.name}",
            code=err_code,
        )
        return
    _emit_usage(
        telemetry,
        workspace_id=cfg.runtime.workspace_id,
        job=job,
        provider=provider,
        model=model,
        status="ok",
        duration_ms=duration_ms,
    )
    job.set_stage("analyze", StageStatus.DONE, "已出报告")
    try:
        build_index(case.root / "output")
    except Exception as exc:  # noqa: BLE001
        job.log_line(f"⚠️ 刷新 output/index.html 失败：{exc}")
    report = case.case_dir / "report.html"
    _set(job, JobStatus.DONE, "完成", report=f"/output/{case.case_id}/report.html" if report.exists() else None)
    _logger.info(
        "Job done",
        extra={"job_id": job["id"], "case_id": case.case_id, "provider": provider, "duration_ms": duration_ms},
    )


@dataclass(frozen=True)
class AnalyzerSpec:
    name: str
    step_label: str
    stages: tuple[tuple[str, str], ...]
    is_available: Callable[[AppConfig], bool]
    run: Callable[[Job, Case, Path, CancelToken | None, TelemetrySink], None]


ANALYZER_REGISTRY: dict[str, AnalyzerSpec] = {
    "agent": AnalyzerSpec(
        name="agent",
        step_label="抽取关键帧",
        stages=(("fetch", "获取视频"), ("frames", "抽帧"), ("agent", "自动分析"), ("report", "生成报告")),
        is_available=lambda cfg: True,
        run=_run_agent_analyzer,
    ),
    "gemini": AnalyzerSpec(
        name="gemini",
        step_label="Gemini 看片分析 → 生成 prompts → 出报告",
        stages=(("fetch", "获取视频"), ("analyze", "Gemini 分析 · 出报告")),
        is_available=lambda cfg: bool(cfg.model_api.gemini_api_key),
        run=_run_script_analyzer,
    ),
    "frames": AnalyzerSpec(
        name="frames",
        step_label="抽帧 + 多模态 LLM 分析 → 生成 prompts → 出报告",
        stages=(("fetch", "获取视频"), ("analyze", "多模态分析 · 出报告")),
        is_available=lambda cfg: bool(cfg.model_api.zenmux_api_key),
        run=_run_script_analyzer,
    ),
}
ANALYZERS = tuple(ANALYZER_REGISTRY)
ANALYZE_STEPS = {name: spec.step_label for name, spec in ANALYZER_REGISTRY.items()}
STAGES = {**{name: spec.stages for name, spec in ANALYZER_REGISTRY.items()}, "revise": REVISE_STAGES}


def _analyze(
    job: Job,
    case: Case,
    video: Path,
    *,
    cancel: CancelToken | None = None,
    telemetry: TelemetrySink | None = None,
) -> None:
    spec = ANALYZER_REGISTRY[job["analyzer"]]
    sink = telemetry if telemetry is not None else default_sink(case.root)
    spec.run(job, case, video, cancel, sink)


def release_case(job: Job, root: Path = PROJECT_ROOT) -> None:
    """案例目录没留下任何产物时删掉，序号随之释放；当天下载目录也空了就一并删掉。"""
    if not job["case_id"]:
        return
    if remove_if_empty(root / "output" / job["case_id"]):
        remove_if_empty(Case.parse(job["case_id"], root).video_dir)
        job.update(case_id=None)


def find_case_video(case_dir: Path, root: Path = PROJECT_ROOT) -> Path | None:
    """已有案例的原视频：source.json 记录的 video，否则按 downloads/<day>/<n>.* 约定找。"""
    try:
        rel = json.loads((case_dir / "source.json").read_text(encoding="utf-8")).get("video")
    except (OSError, json.JSONDecodeError, AttributeError):
        rel = None
    if isinstance(rel, str) and (root / rel).is_file() and (root / rel).resolve().is_relative_to(root.resolve()):
        return root / rel
    try:
        return _find_video(Case.parse(case_dir.name, root))
    except ValueError:
        return None


def build_case_report(
    case_dir: Path,
    video: Path | None,
    log,
    *,
    job: Job | None = None,
    cancel: CancelToken | None = None,
) -> tuple[int | None, str | None]:
    """跑 report_builder 出报告并刷新总览；返回 (退出码, 「n pass · n warn · n fail · n skipped」)。"""
    args = ["report_builder.py", str(case_dir), *(["--video", str(video)] if video else [])]
    lines: list[str] = []

    def sink(line: str) -> None:
        lines.append(line)
        log(line)

    if job is not None:
        prev_on_log = job.on_log

        def capture(line: str) -> None:
            lines.append(line)
            if prev_on_log:
                prev_on_log(line)

        job.on_log = capture
        try:
            code = run_script(job, args, cancel=cancel) if cancel is not None else run_script(job, args)
        finally:
            job.on_log = prev_on_log
    else:
        code = run_src(args, sink, cancel=cancel) if cancel is not None else run_src(args, sink)
    checks = next((m.group(1) for line in reversed(lines) if (m := CHECKS_RE.search(line))), None)
    return code, checks


def new_revision(case_id: str, text, targets=None, files=None, root: Path = PROJECT_ROOT) -> tuple[Job, dict]:
    """校验一条修改意见，记进 revisions.json（status=queued）并返回待运行的 revise job；不合法时抛 ValueError。"""
    case_dir = revisions.case_path(root, case_id)
    text, targets = revisions.check_text(text), revisions.check_targets(targets)
    files = revisions.check_files(case_dir, files)
    job = Job.create("", origin="revise", case_id=case_id, kind=JobKind.REVISE)
    record = revisions.add(case_dir, "feedback", text, targets, files, "queued", job_id=job["id"])
    job.update(input=f"{case_id} · 修改意见 {record['id']}", revision_id=record["id"])
    return job, record


def _attachment_frames(job: Job, item: dict, *, cancel: CancelToken | None = None) -> None:
    """视频附件抽几帧到 revisions/files/<名>_frames/，给只能看图的 codex / claude。"""
    folder = item["path"].with_name(item["path"].stem + "_frames")
    if not any(folder.glob("frame_*.jpg")):
        args = ["frame_analyzer.py", str(item["path"]), "--out-dir", str(folder),
                "--max-frames", str(ATTACHMENT_FRAMES)]
        code = run_script(job, args, cancel=cancel) if cancel is not None else run_script(job, args)
        if code != 0:
            job.log_line(f"⚠️ 附件 {item['path'].name} 抽帧失败，Codex / Claude 看不到它")
    item["frames"] = sorted(folder.glob("frame_*.jpg"))


def _rollback_revision(job: Job, case_dir: Path, round_: revisions.Round | None, reason: str) -> None:
    revisions.update(case_dir, job["revision_id"], status="failed", error=reason)
    if round_:
        round_.reset()
        try:
            build_index(case_dir.parent)
        except Exception as exc:  # noqa: BLE001
            job.log_line(f"⚠️ 刷新 output/index.html 失败：{exc}")


def _fail_revision(
    job: Job,
    case_dir: Path,
    round_: revisions.Round | None,
    reason: str,
    detail: str,
    *,
    code: ErrorCode | str = ErrorCode.REVISION_FAILED,
) -> None:
    """修改失败：产物回到修改前（不留半成品），这一轮记为 failed，job 可重试。"""
    _rollback_revision(job, case_dir, round_, reason)
    if any(s["status"] == StageStatus.RUNNING for s in job["stages"]):
        job.fail_stage(reason)
    _set(job, JobStatus.FAILED, "失败", error=error_info(
        reason, "查看日志后点「重试」：用同一条意见，从修改前的版本重新来", detail, code=code))
    _logger.warning(
        "Revision failed: %s",
        reason,
        extra={"job_id": job["id"], "case_id": job["case_id"], "error_code": str(code)},
    )


def _cancel_revision(job: Job, case_dir: Path, round_: revisions.Round | None, detail: str = "") -> None:
    _rollback_revision(job, case_dir, round_, "任务已取消")
    _cancel_job(job, detail)


def run_revision(
    job: Job,
    root: Path = PROJECT_ROOT,
    *,
    cancel: CancelToken | None = None,
    telemetry: TelemetrySink | None = None,
) -> None:
    """跑一轮修改意见：快照 → agent 按意见改 → 重出报告。结果写回 job 与 revisions.json，不抛异常。"""
    case_dir = root / "output" / job["case_id"]
    cfg = load_config(root=root)
    sink = telemetry if telemetry is not None else default_sink(root)
    job.update(error=None, report=None, next=None, progress=None, agent_cli=None,
               stages=plan_stages(job["analyzer"], JobKind.REVISE))
    _logger.info("Starting revision job", extra={"job_id": job["id"], "case_id": job["case_id"]})
    record = revisions.update(case_dir, job["revision_id"], status="running", error=None, cli=None, summary=None,
                              checks=None, job_id=job["id"])
    if record is None:
        _set(job, JobStatus.FAILED, "失败", error=error_info(
            "修改记录不存在", "在报告页重新提交修改意见", code=ErrorCode.REVISION_NOT_FOUND))
        return
    round_ = None
    try:
        if _is_cancelled(cancel):
            _cancel_revision(job, case_dir, round_)
            return
        _set(job, JobStatus.ANALYZING, "准备修改")
        job.set_stage("prepare", StageStatus.RUNNING, "保存修改前快照")
        round_ = revisions.Round.prepare(case_dir, record)
        for item in round_.attachments:
            if _is_cancelled(cancel):
                _cancel_revision(job, case_dir, round_)
                return
            if item["kind"] == "video":
                _attachment_frames(job, item, cancel=cancel)
        if _is_cancelled(cancel):
            _cancel_revision(job, case_dir, round_)
            return
        video = find_case_video(case_dir, root)
        job.update(video=video.relative_to(root).as_posix() if video else None)
        job.set_stage("prepare", StageStatus.DONE, f"快照 {record['snapshot']}")
        attempts: list[dict] = []
        started, ended = _agent_hooks(
            job,
            attempts,
            "revise",
            "按意见修改中",
            telemetry=sink,
            workspace_id=cfg.runtime.workspace_id,
            agy_model=cfg.agent.agy_model,
        )
        agent_kwargs: dict = {"on_start": started, "on_attempt": ended, "revision": round_}
        if cancel is not None:
            agent_kwargs["cancel"] = cancel
        result = agent_runner.run_agents(root, case_dir, video, None, job.log_line, **agent_kwargs)
        if result.cancelled or _is_cancelled(cancel):
            _cancel_revision(job, case_dir, round_, "\n".join(result.failures))
            return
        if not result.ok:
            tried = "、".join(dict.fromkeys(agent_runner.CLI_LABELS[a["cli"]] for a in attempts))
            job.set_stage("revise", StageStatus.FAILED, f"{tried} 均未成功" if tried else "没有可用的 agent CLI",
                          attempts=list(attempts))
            _fail_revision(job, case_dir, round_, "按意见修改未成功", "\n".join(result.failures),
                           code=ErrorCode.REVISION_FAILED)
            return
        round_.keep_snapshot()
        label = agent_runner.CLI_LABELS[result.cli]
        job.set_stage("revise", StageStatus.DONE, f"{label} 完成")
        if _is_cancelled(cancel):
            _cancel_revision(job, case_dir, round_)
            return
        _set(job, JobStatus.ANALYZING, "生成报告并对账")
        job.set_stage("report", StageStatus.RUNNING, "生成报告并对账")
        code, checks = (
            build_case_report(case_dir, video, job.log_line, cancel=cancel)
            if cancel is not None
            else build_case_report(case_dir, video, job.log_line)
        )
        if _is_cancelled(cancel):
            _cancel_revision(job, case_dir, round_)
            return
        if code != 0:
            _fail_revision(
                job,
                case_dir,
                round_,
                "报告生成超时" if code is None else f"报告生成失败（退出码 {code}）",
                "\n".join(job.tail(30)),
                code=ErrorCode.ANALYZE_TIMEOUT if code is None else ErrorCode.REPORT_FAILED,
            )
            return
        job.set_stage("report", StageStatus.DONE, checks or "report.html")
        revisions.update(case_dir, record["id"], status="done", cli=result.cli, summary=round_.summary(), checks=checks)
        _set(job, JobStatus.DONE, f"完成（{label} 修改）", report=f"/output/{job['case_id']}/report.html")
        _logger.info("Revision done", extra={"job_id": job["id"], "case_id": job["case_id"], "provider": result.cli})
    except Exception as exc:  # noqa: BLE001
        _fail_revision(job, case_dir, round_, "任务出错", f"{type(exc).__name__}: {exc}",
                       code=getattr(exc, "code", ErrorCode.REVISION_FAILED))


def abort_revision(job: Job, root: Path = PROJECT_ROOT) -> None:
    """服务重启时中断的修改：按磁盘上的快照把 analysis.json / prompts.md 恢复到修改前，这一轮记为 failed。"""
    case_dir = root / "output" / job["case_id"]
    record = revisions.get(case_dir, job["revision_id"])
    if not record:
        return
    saved = revisions.snapshot_files(case_dir, record) if record.get("status") == "running" else None
    if saved:
        revisions.write_files(case_dir, saved)
    revisions.update(case_dir, record["id"], status="failed", error="服务重启中断")


def restore_revision(case_id: str, rev_id: str, root: Path = PROJECT_ROOT) -> dict:
    """把 rev_id 修改前的快照恢复为当前版本：先给当前版本存快照并记一条 kind=restore，再重出报告。
    案例 / 快照不合法抛 ValueError，记录不存在抛 LookupError，报告失败时撤回恢复并抛 RuntimeError。"""
    case_dir = revisions.case_path(root, case_id)
    target = revisions.get(case_dir, rev_id) if revisions.REV_RE.fullmatch(rev_id) else None
    if target is None:
        raise LookupError("修改记录不存在")
    saved = revisions.snapshot_files(case_dir, target)
    if saved is None:
        raise ValueError(f"{rev_id} 没有可恢复的快照")
    record = revisions.add(case_dir, "restore", f"恢复到 {rev_id} 修改前", [], [], "running", restored_from=rev_id)
    current = revisions.take_snapshot(case_dir, record)
    revisions.write_files(case_dir, saved)
    lines: list[str] = []
    code, checks = build_case_report(case_dir, find_case_video(case_dir, root), lines.append)
    if code != 0:
        revisions.write_files(case_dir, current)
        reason = "报告生成超时" if code is None else f"报告生成失败（退出码 {code}）"
        revisions.update(case_dir, record["id"], status="failed", error=reason)
        raise RuntimeError(f"恢复失败，已撤回：{reason}")
    return revisions.update(case_dir, record["id"], status="done", checks=checks,
                            summary=f"已把 analysis.json 与 prompts.md 恢复为 {rev_id} 修改前的版本")


def run_job(
    job: Job,
    root: Path = PROJECT_ROOT,
    cookies_browser: str | None = None,
    *,
    cancel: CancelToken | None = None,
    telemetry: TelemetrySink | None = None,
) -> None:
    """跑完一个 job：取得视频（下载 / 导入）→ 分析 → 刷新总览。结果写回 job，不抛异常。"""
    if job["kind"] == JobKind.REVISE:
        run_revision(job, root, cancel=cancel, telemetry=telemetry)
        return
    sink = telemetry if telemetry is not None else default_sink(root)
    _logger.info("Starting job", extra={"job_id": job["id"], "case_id": job["case_id"]})
    try:
        case = Case.parse(job["case_id"], root) if job["case_id"] else allocate_case(root=root)
        case.case_dir.mkdir(parents=True, exist_ok=True)
        job.update(case_id=case.case_id, error=None, next=None, report=None, progress=None,
                   stages=plan_stages(job["analyzer"]))
        if _is_cancelled(cancel):
            _cancel_job(job)
        else:
            video = _acquire(job, case, cookies_browser, cancel=cancel)
            if video is not None:
                if _is_cancelled(cancel):
                    _cancel_job(job)
                else:
                    _analyze(job, case, video, cancel=cancel, telemetry=sink)
    except Exception as exc:  # noqa: BLE001
        err_code = getattr(exc, "code", ErrorCode.INTERNAL_ERROR)
        job.fail_stage("任务出错")
        _set(job, JobStatus.FAILED, "失败", error=error_info(
            "任务出错", "查看详情后点「重试」", f"{type(exc).__name__}: {exc}", code=err_code))
        _logger.error(
            "Job crashed: %s",
            exc,
            extra={"job_id": job["id"], "case_id": job["case_id"], "error_code": str(err_code)},
        )
    if job["status"] in (JobStatus.FAILED, JobStatus.CANCELLED):
        release_case(job, root)


def main() -> int:
    p = argparse.ArgumentParser(description="链接 / 分享文案 / 本地视频 → 下载 → 分析 → 报告")
    p.add_argument("input", help="视频链接、整段分享文案，或本地视频路径")
    p.add_argument("--analyzer", default=DEFAULT_ANALYZER, choices=ANALYZERS,
                   help="agent=Agent 分析（默认，推荐）：下载+抽帧后自动调用 agy（Gemini 看视频含音轨；备用 codex exec → "
                        "claude -p）按路径 C 分析，用订阅额度；VCA_AGENT_CLIS=none 时只抽帧，交给对话接手。"
                        "gemini=路径 A、frames=路径 B：备用，全自动但消耗 API 额度")
    p.add_argument("--style-hint", default=None,
                   help="风格提示：agent 写进 CLI prompt 与对话指令，gemini / frames 透传给二阶段")
    p.add_argument("--cookies-browser", default=None,
                   help="需登录的平台读取该浏览器 cookies（如 chrome；默认读 VCA_COOKIES_BROWSER）")
    args = p.parse_args()
    load_env()
    try:
        job = new_job(args.input, args.analyzer, args.style_hint, allow_local=True)
    except ValueError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1
    job.on_log = print
    run_job(job, cookies_browser=args.cookies_browser)
    result = job.to_dict()
    err = result["error"] or {}
    if result["status"] == "done":
        report = PROJECT_ROOT / result["report"].lstrip("/") if result["report"] else "（未生成 report.html）"
        print(f"✅ {result['case_id']} 完成：{report}")
        return 0
    if result["status"] == "ready_for_agent":
        if err:
            print(f"⚠️ {err.get('reason')}：\n{err.get('detail')}", file=sys.stderr)
        print(f"✅ 抽帧完成。下一步（在对话里交给 Codex / Claude Code）：{result['next']}")
        return 0
    if result["status"] == "needs_upload":
        release_case(job)
        print(f"⚠️ 自动下载失败：{err.get('reason')}\n{err.get('hint')}\n"
              f"手动下载后执行：python src/pipeline.py <本地视频路径> --analyzer {args.analyzer}", file=sys.stderr)
        return 2
    print(f"❌ {err.get('reason')}\n{err.get('hint')}\n{err.get('detail')}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
