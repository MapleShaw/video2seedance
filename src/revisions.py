#!/usr/bin/env python3
"""
revisions.py

案例「修改意见 → 二次优化」的版本记录，服务与对话内共用同一套目录约定（见 SKILL.md「修改意见 SOP」）：

  output/<case>/revisions.json          {"schema": 1, "revisions": [...]}，每轮一条记录
  output/<case>/revisions/vN/           第 N 轮修改**前**的 analysis.json + prompts.md
  output/<case>/revisions/rN_notes.md   agent 写的修改说明（改了哪些块、为什么、哪些没采纳）
  output/<case>/revisions/files/        用户上传的问题图 / 视频（视频附件的抽帧在 <名>_frames/）

Round 是交给 agent_runner 的一轮修改：意见、范围、附件、历史，以及修改前产物的字节副本（判断是否有改动、失败回滚）。
"""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from config import TZ, now_iso, write_json_atomic
from domain import RevisionKind, RevisionStatus

SCHEMA = 1
CASE_RE = re.compile(r"[0-9]{4}_[0-9]{3,}(?:_[A-Za-z0-9]+)?")
REV_RE = re.compile(r"r[1-9][0-9]{0,4}")
VERSIONS = ("A", "B", "C")
TARGETS = ("all", "analysis", *VERSIONS, *(f"{v}.{part}" for v in VERSIONS for part in ("image", "video")))
MAX_TEXT = 4000
MAX_FILES = 10
FILE_KINDS = {".jpg": ("image", 20), ".jpeg": ("image", 20), ".png": ("image", 20), ".webp": ("image", 20),
              ".mp4": ("video", 300), ".mov": ("video", 300), ".webm": ("video", 300)}
SNAPSHOT_FILES = ("analysis.json", "prompts.md")
BASELINE_FILES = (*SNAPSHOT_FILES, "prompt_history.json", "report.html")
FILES_DIR = "revisions/files"
SUMMARY_LIMIT = 2000

_lock = threading.RLock()


def case_path(root: Path, case_id: str) -> Path:
    """校验案例 ID 并返回已有案例目录；需要 analysis.json 与 prompts.md 都在。不合法时抛 ValueError。"""
    if not isinstance(case_id, str) or not CASE_RE.fullmatch(case_id):
        raise ValueError("案例编号不合法")
    case_dir = root / "output" / case_id
    if not (case_dir / "analysis.json").is_file():
        raise ValueError(f"案例 {case_id} 不存在")
    if not (case_dir / "prompts.md").is_file():
        raise ValueError(f"案例 {case_id} 没有 prompts.md，暂不支持修改意见")
    return case_dir


def file_kind(name: str) -> tuple[str, int] | None:
    """附件扩展名 → (image | video, 上限 MB)；不支持时返回 None。"""
    return FILE_KINDS.get(Path(name).suffix.lower())


def safe_name(name: str) -> str:
    stem, ext = Path(name).stem, Path(name).suffix.lower()
    stem = re.sub(r"[^\w.-]+", "_", stem).strip("._")[:80] or "file"
    return stem + ext


def sniff(head: bytes, kind: str) -> bool:
    """按文件头确认确实是图片 / 视频，避免把任意文件交给 agent 读。"""
    if kind == "image":
        return head.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")) or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")
    return head[4:8] == b"ftyp" or head.startswith(b"\x1a\x45\xdf\xa3")


def feedback_dest(case_dir: Path, name: str) -> Path:
    folder = case_dir / FILES_DIR
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(TZ).strftime("%Y%m%d-%H%M%S%f")[:-3]
    return folder / f"{stamp}_{safe_name(name)}"


def check_files(case_dir: Path, files) -> list[str]:
    """请求里的附件必须是本案例 revisions/files/ 下已上传的图片 / 视频；返回去重后的相对路径。"""
    if files is None:
        return []
    if not isinstance(files, list) or len(files) > MAX_FILES:
        raise ValueError(f"files 应为不超过 {MAX_FILES} 个附件路径的列表")
    folder = (case_dir / FILES_DIR).resolve()
    picked = []
    for rel in files:
        if not isinstance(rel, str) or not rel.startswith(FILES_DIR + "/") or rel.count("/") != 2:
            raise ValueError(f"附件路径不合法：{rel}")
        path = (case_dir / rel).resolve()
        if path.parent != folder or not path.is_file() or not file_kind(path.name):
            raise ValueError(f"附件不存在：{rel}")
        if rel not in picked:
            picked.append(rel)
    return picked


def check_targets(targets) -> list[str]:
    if targets in (None, []):
        return ["all"]
    if not isinstance(targets, list) or any(t not in TARGETS for t in targets):
        raise ValueError(f"targets 只能取 {' / '.join(TARGETS)}")
    picked = list(dict.fromkeys(targets))
    return ["all"] if "all" in picked else picked


def check_text(text) -> str:
    text = text.strip() if isinstance(text, str) else ""
    if not text:
        raise ValueError("请填写修改意见")
    if len(text) > MAX_TEXT:
        raise ValueError(f"修改意见不能超过 {MAX_TEXT} 字")
    return text


def _path(case_dir: Path) -> Path:
    return case_dir / "revisions.json"


def load(case_dir: Path) -> list[dict]:
    try:
        data = json.loads(_path(case_dir).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    items = data.get("revisions") if isinstance(data, dict) else None
    return [r for r in items if isinstance(r, dict)] if isinstance(items, list) else []


def _save(case_dir: Path, items: list[dict]) -> None:
    write_json_atomic(_path(case_dir), {"schema": SCHEMA, "revisions": items})


def get(case_dir: Path, rev_id: str) -> dict | None:
    return next((r for r in load(case_dir) if r.get("id") == rev_id), None)


def add(case_dir: Path, kind: RevisionKind | str, text: str, targets: list[str], files: list[str],
        status: RevisionStatus | str,
        restored_from: str | None = None, job_id: str | None = None) -> dict:
    """追加一轮记录；snapshot 预先定为 revisions/vN/（N 与记录序号相同），真正写入在 take_snapshot。"""
    normalized_kind = RevisionKind(kind).value
    normalized_status = RevisionStatus(status).value
    with _lock:
        items = load(case_dir)
        n = max((int(r.get("n") or 0) for r in items), default=0) + 1
        record = {"id": f"r{n}", "n": n, "kind": normalized_kind, "created_at": now_iso(), "text": text,
                  "targets": targets, "files": files, "status": normalized_status, "job_id": job_id, "cli": None,
                  "summary": None, "snapshot": f"revisions/v{n}/", "checks": None, "error": None,
                  "restored_from": restored_from}
        _save(case_dir, [*items, record])
        return record


def update(case_dir: Path, rev_id: str, **changes) -> dict | None:
    if changes.get("status") is not None:
        changes["status"] = RevisionStatus(changes["status"]).value
    if changes.get("kind") is not None:
        changes["kind"] = RevisionKind(changes["kind"]).value
    with _lock:
        items = load(case_dir)
        for record in items:
            if record.get("id") == rev_id:
                record.update(changes)
                _save(case_dir, items)
                return record
    return None


def read_files(case_dir: Path, names=BASELINE_FILES) -> dict[str, bytes | None]:
    return {name: (case_dir / name).read_bytes() if (case_dir / name).is_file() else None for name in names}


def write_files(case_dir: Path, contents: dict[str, bytes | None]) -> None:
    for name, data in contents.items():
        if data is None:
            (case_dir / name).unlink(missing_ok=True)
        else:
            (case_dir / name).write_bytes(data)


def take_snapshot(case_dir: Path, record: dict) -> dict[str, bytes | None]:
    """把当前 analysis.json + prompts.md 存进该轮的 revisions/vN/，返回当前产物字节（含报告与 prompt_history）。"""
    current = read_files(case_dir)
    folder = case_dir / record["snapshot"]
    folder.mkdir(parents=True, exist_ok=True)
    write_files(folder, {name: current[name] for name in SNAPSHOT_FILES})
    return current


def snapshot_files(case_dir: Path, record: dict) -> dict[str, bytes] | None:
    folder = case_dir / (record.get("snapshot") or "")
    if not record.get("snapshot") or not all((folder / name).is_file() for name in SNAPSHOT_FILES):
        return None
    return {name: (folder / name).read_bytes() for name in SNAPSHOT_FILES}


@dataclass
class Round:
    """交给 agent 的一轮修改。attachments: [{"path": Path, "kind": image|video, "frames": [Path]}]。"""
    case_dir: Path
    record: dict
    history: list[dict] = field(default_factory=list)
    attachments: list[dict] = field(default_factory=list)
    baseline: dict[str, bytes | None] = field(default_factory=dict)

    @classmethod
    def prepare(cls, case_dir: Path, record: dict) -> Round:
        history = [r for r in load(case_dir) if int(r.get("n") or 0) < record["n"]]
        attachments = [{"path": case_dir / rel, "kind": (file_kind(rel) or ("image", 0))[0], "frames": []}
                       for rel in record.get("files") or []]
        return cls(case_dir, record, history, attachments, take_snapshot(case_dir, record))

    @property
    def rev_id(self) -> str:
        return self.record["id"]

    @property
    def notes(self) -> Path:
        return self.case_dir / "revisions" / f"{self.rev_id}_notes.md"

    def images(self) -> list[Path]:
        """codex -i / claude Read 要看的图：图片附件本身 + 视频附件抽出的帧。"""
        return [p for a in self.attachments for p in ([a["path"]] if a["kind"] == "image" else a["frames"])]

    def protected(self) -> list[Path]:
        """agent 不得改写的版本数据：revisions.json、各轮快照与附件目录。"""
        folder = self.case_dir / "revisions"
        return [_path(self.case_dir), *sorted(p for p in folder.iterdir() if p.is_dir())] if folder.is_dir() else []

    def changed(self) -> bool:
        current = read_files(self.case_dir, SNAPSHOT_FILES)
        return any(current[name] != self.baseline.get(name) for name in SNAPSHOT_FILES)

    def reset(self) -> None:
        """回到修改前：恢复 analysis.json / prompts.md / prompt_history.json / report.html，删掉本轮 notes。"""
        write_files(self.case_dir, self.baseline)
        self.notes.unlink(missing_ok=True)

    def keep_snapshot(self) -> None:
        """agent 若误动了快照，按内存里的修改前副本重写。"""
        folder = self.case_dir / self.record["snapshot"]
        folder.mkdir(parents=True, exist_ok=True)
        write_files(folder, {name: self.baseline[name] for name in SNAPSHOT_FILES})

    def summary(self) -> str:
        try:
            text = self.notes.read_text(encoding="utf-8").strip()
        except OSError:
            text = ""
        if not text:
            return "（agent 没有写修改说明，详见任务日志）"
        return text if len(text) <= SUMMARY_LIMIT else text[:SUMMARY_LIMIT] + "…"
