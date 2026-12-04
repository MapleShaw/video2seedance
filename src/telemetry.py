"""Usage telemetry event schema and non-throwing JSONL sink."""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol

from config import load_config

_logger = logging.getLogger("vca.telemetry")


@dataclass
class UsageEvent:
    ts: str
    workspace_id: str
    job_id: str | None
    case_id: str | None
    kind: str
    analyzer: str
    provider: str
    model: str | None = None
    status: str = "ok"
    duration_ms: int = 0
    tokens: dict | None = None
    cost_usd: float | None = None
    error_code: str | None = None
    schema: int = 1

    def to_dict(self) -> dict:
        return asdict(self)


class TelemetrySink(Protocol):
    def emit(self, event: UsageEvent) -> None: ...


class NullTelemetrySink:
    def emit(self, event: UsageEvent) -> None:
        return None


class JsonlTelemetrySink:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def emit(self, event: UsageEvent) -> None:
        line = json.dumps(event.to_dict(), ensure_ascii=False) + "\n"
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line)
            except OSError as exc:
                _logger.warning("Failed to append usage telemetry to %s: %s", self.path, exc)


def default_sink(root: Path | None = None) -> JsonlTelemetrySink:
    return JsonlTelemetrySink(load_config(root=root).paths.usage_log_path)
