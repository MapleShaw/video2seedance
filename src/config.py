"""Unified configuration and low-level path/env utilities for video-case-analyzer."""
from __future__ import annotations

import json
import os
import secrets
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SRC_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SRC_DIR.parent
TZ = ZoneInfo("Asia/Shanghai")
VIDEO_EXTS = (".mp4", ".mov", ".webm", ".mkv", ".m4v")
SECRET_ENV_KEYS = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "ZENMUX_API_KEY",
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "ANTHROPIC_API_KEY",
)
CHILD_ENV_DROP = (*SECRET_ENV_KEYS, "CLAUDECODE")
DEFAULT_ZENMUX_BASE_URL = "https://zenmux.ai/api/v1"

_VALID_AGENT_CLIS = ("agy", "codex", "claude")
_DEFAULT_AGENT_CLIS_RAW = "agy,codex,claude"
_DEFAULT_AGENT_TIMEOUT_S = 1800
_MIN_AGENT_TIMEOUT_S = 60
_DEFAULT_AGY_MODEL = "gemini-4-neon-high"
_DEFAULT_VISION_MODEL = "anthropic/claude-sonnet-4.6"
_DEFAULT_SEEDANCE_MODEL = "anthropic/claude-sonnet-4.6"
_FALSE_STRINGS = frozenset({"0", "false", "no", "off"})
_DISABLED_CLIS_STRINGS = frozenset({"", "none", "off", "0"})


def now_iso(tz: ZoneInfo = TZ) -> str:
    return datetime.now(tz).isoformat(timespec="seconds")


def load_env(root: Path = PROJECT_ROOT) -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(Path(root) / ".env")


def write_json_atomic(path: Path, data) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f".{target.name}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(6)}.tmp"
    tmp_path = target.parent / tmp_name
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    try:
        with tmp_path.open("w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
        tmp_path.replace(target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def redact_secrets(text: str, env: Mapping[str, str] | None = None) -> str:
    if not text:
        return text
    source = os.environ if env is None else env
    secrets_to_mask = sorted(
        {
            value
            for key in SECRET_ENV_KEYS
            if (value := source.get(key)) and len(value) >= 4
        },
        key=len,
        reverse=True,
    )
    redacted = text
    for secret_value in secrets_to_mask:
        redacted = redacted.replace(secret_value, "***")
    return redacted


@dataclass(frozen=True)
class PathsConfig:
    root: Path
    output_dir: Path
    downloads_dir: Path
    goodcase_dir: Path
    usage_log_path: Path
    agy_brain_dir: Path


@dataclass(frozen=True)
class ServerConfig:
    host: str
    port: int
    workers: int
    max_upload_bytes: int
    max_json_bytes: int
    keep_jobs: int
    chunk_bytes: int


@dataclass(frozen=True)
class AgentConfig:
    clis: tuple[str, ...]
    timeout_s: int
    agy_model: str


@dataclass(frozen=True)
class DownloadConfig:
    enabled: bool
    cookies_browser: str
    chrome_path: str
    timeout_s: int
    browser_timeout_s: int


@dataclass(frozen=True)
class ModelApiConfig:
    gemini_api_key: str
    zenmux_api_key: str
    zenmux_base_url: str
    vision_model: str
    seedance_model: str
    seedance_skill_path: Path | None


@dataclass(frozen=True)
class RuntimeConfig:
    timezone: ZoneInfo
    workspace_id: str
    analyze_timeout_s: int
    log_level: str
    log_format: str


@dataclass(frozen=True)
class AppConfig:
    paths: PathsConfig
    server: ServerConfig
    agent: AgentConfig
    download: DownloadConfig
    model_api: ModelApiConfig
    runtime: RuntimeConfig


def _parse_int(
    source: Mapping[str, str],
    key: str,
    default: int,
    *,
    minimum: int | None = None,
) -> int:
    raw = source.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        return default
    if minimum is not None:
        return max(minimum, value)
    return value


def _parse_bool(source: Mapping[str, str], key: str, default: bool) -> bool:
    raw = source.get(key)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() not in _FALSE_STRINGS


def _parse_agent_clis(source: Mapping[str, str]) -> tuple[str, ...]:
    raw = source.get("VCA_AGENT_CLIS")
    if raw is None:
        raw_normalized = _DEFAULT_AGENT_CLIS_RAW
    else:
        raw_normalized = raw.strip().lower()
    if raw_normalized in _DISABLED_CLIS_STRINGS:
        return ()
    ordered = dict.fromkeys(part.strip() for part in raw_normalized.split(","))
    return tuple(name for name in ordered if name in _VALID_AGENT_CLIS)


def _resolve_path(source: Mapping[str, str], key: str, default: Path, base: Path) -> Path:
    raw = source.get(key, "").strip()
    if not raw:
        return default
    candidate = Path(raw).expanduser()
    return candidate if candidate.is_absolute() else base / candidate


def _parse_timezone(source: Mapping[str, str]) -> ZoneInfo:
    raw = source.get("VCA_TIMEZONE", "").strip()
    if not raw:
        return TZ
    try:
        return ZoneInfo(raw)
    except ZoneInfoNotFoundError:
        return TZ


def load_config(env: Mapping[str, str] | None = None, root: Path | None = None) -> AppConfig:
    source = os.environ if env is None else env
    resolved_root = Path(root).resolve() if root is not None else PROJECT_ROOT

    output_dir = _resolve_path(source, "VCA_OUTPUT_DIR", resolved_root / "output", resolved_root)
    downloads_dir = _resolve_path(source, "VCA_DOWNLOADS_DIR", resolved_root / "downloads", resolved_root)
    goodcase_dir = _resolve_path(source, "VCA_GOODCASE_DIR", resolved_root / "goodcase", resolved_root)
    usage_log_path = _resolve_path(source, "VCA_USAGE_LOG_PATH", output_dir / ".usage.jsonl", resolved_root)
    agy_brain_default = Path.home() / ".gemini" / "antigravity-cli" / "brain"
    agy_brain_dir = _resolve_path(source, "VCA_AGY_BRAIN_DIR", agy_brain_default, resolved_root)

    paths = PathsConfig(
        root=resolved_root,
        output_dir=output_dir,
        downloads_dir=downloads_dir,
        goodcase_dir=goodcase_dir,
        usage_log_path=usage_log_path,
        agy_brain_dir=agy_brain_dir,
    )

    server = ServerConfig(
        host=source.get("VCA_HOST", "").strip() or "127.0.0.1",
        port=_parse_int(source, "VCA_PORT", 8765, minimum=0),
        workers=_parse_int(source, "VCA_WORKERS", 1, minimum=1),
        max_upload_bytes=_parse_int(source, "VCA_MAX_UPLOAD_BYTES", 2 * 1024 ** 3, minimum=1),
        max_json_bytes=_parse_int(source, "VCA_MAX_JSON_BYTES", 64 * 1024, minimum=1),
        keep_jobs=_parse_int(source, "VCA_KEEP_JOBS", 50, minimum=1),
        chunk_bytes=_parse_int(source, "VCA_CHUNK_BYTES", 256 * 1024, minimum=1),
    )

    agent = AgentConfig(
        clis=_parse_agent_clis(source),
        timeout_s=_parse_int(
            source,
            "VCA_AGENT_TIMEOUT",
            _DEFAULT_AGENT_TIMEOUT_S,
            minimum=_MIN_AGENT_TIMEOUT_S,
        ),
        agy_model=source.get("VCA_AGY_MODEL", "").strip() or _DEFAULT_AGY_MODEL,
    )

    download = DownloadConfig(
        enabled=_parse_bool(source, "VCA_ENABLE_DOWNLOAD", True),
        cookies_browser=source.get("VCA_COOKIES_BROWSER", "").strip(),
        chrome_path=source.get("VCA_CHROME_PATH", "").strip(),
        timeout_s=_parse_int(source, "VCA_DOWNLOAD_TIMEOUT", 300, minimum=1),
        browser_timeout_s=_parse_int(source, "VCA_BROWSER_TIMEOUT", 60, minimum=1),
    )

    skill_raw = source.get("SEEDANCE_SKILL_PATH", "").strip()
    model_api = ModelApiConfig(
        gemini_api_key=source.get("GEMINI_API_KEY", "").strip() or source.get("GOOGLE_API_KEY", "").strip(),
        zenmux_api_key=source.get("ZENMUX_API_KEY", "").strip(),
        zenmux_base_url=source.get("ZENMUX_BASE_URL", "").strip() or DEFAULT_ZENMUX_BASE_URL,
        vision_model=source.get("VISION_MODEL", "").strip() or _DEFAULT_VISION_MODEL,
        seedance_model=source.get("SEEDANCE_MODEL", "").strip() or _DEFAULT_SEEDANCE_MODEL,
        seedance_skill_path=Path(skill_raw).expanduser() if skill_raw else None,
    )

    raw_log_format = source.get("VCA_LOG_FORMAT", "").strip().lower()
    runtime = RuntimeConfig(
        timezone=_parse_timezone(source),
        workspace_id=source.get("VCA_WORKSPACE_ID", "").strip() or "local",
        analyze_timeout_s=_parse_int(source, "VCA_ANALYZE_TIMEOUT", 3600, minimum=1),
        log_level=source.get("VCA_LOG_LEVEL", "").strip().upper() or "INFO",
        log_format="json" if raw_log_format == "json" else "text",
    )

    return AppConfig(
        paths=paths,
        server=server,
        agent=agent,
        download=download,
        model_api=model_api,
        runtime=runtime,
    )
