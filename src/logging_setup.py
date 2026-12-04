"""Structured stderr logging setup for video-case-analyzer."""
from __future__ import annotations

import json
import logging
import sys

from config import load_config, now_iso

_ROOT_LOGGER_NAME = "vca"
_CONTEXT_FIELDS = ("job_id", "case_id", "stage", "error_code", "duration_ms", "provider")


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": now_iso(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for field_name in _CONTEXT_FIELDS:
            value = getattr(record, field_name, None)
            if value is not None:
                payload[field_name] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


class _TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        parts = [f"{now_iso()} [{record.levelname}] {record.name}: {record.getMessage()}"]
        context_items = []
        for field_name in _CONTEXT_FIELDS:
            value = getattr(record, field_name, None)
            if value is not None and value != "":
                context_items.append(f"{field_name}={value}")
        if context_items:
            parts.append(" ".join(context_items))
        message = " | ".join(parts)
        if record.exc_info:
            message = f"{message}\n{self.formatException(record.exc_info)}"
        return message


def _resolve_level(level: str) -> int:
    parsed = getattr(logging, level.upper(), None)
    return parsed if isinstance(parsed, int) else logging.INFO


def configure_logging(level: str | None = None, fmt: str | None = None) -> logging.Logger:
    runtime = load_config().runtime if (level is None or fmt is None) else None
    resolved_level = (level if level is not None else runtime.log_level).strip().upper() or "INFO"
    resolved_fmt = (fmt if fmt is not None else runtime.log_format).strip().lower()

    logger = logging.getLogger(_ROOT_LOGGER_NAME)
    logger.setLevel(_resolve_level(resolved_level))
    logger.propagate = False

    formatter: logging.Formatter = _JsonFormatter() if resolved_fmt == "json" else _TextFormatter()
    handler = next((item for item in logger.handlers if getattr(item, "_vca_handler", False)), None)
    if handler is None:
        handler = logging.StreamHandler(sys.stderr)
        setattr(handler, "_vca_handler", True)
        logger.addHandler(handler)
    elif isinstance(handler, logging.StreamHandler):
        handler.setStream(sys.stderr)
    handler.setFormatter(formatter)
    return logger


def get_logger(name: str = _ROOT_LOGGER_NAME) -> logging.Logger:
    if not name or name == _ROOT_LOGGER_NAME:
        return logging.getLogger(_ROOT_LOGGER_NAME)
    if name.startswith(f"{_ROOT_LOGGER_NAME}."):
        return logging.getLogger(name)
    return logging.getLogger(f"{_ROOT_LOGGER_NAME}.{name}")
