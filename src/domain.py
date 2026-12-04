"""Domain enums, status groups, error codes, and cooperative cancellation token."""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from enum import StrEnum

_logger = logging.getLogger("vca.domain")


class JobStatus(StrEnum):
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    ANALYZING = "analyzing"
    AGENT_RUNNING = "agent_running"
    NEEDS_UPLOAD = "needs_upload"
    READY_FOR_AGENT = "ready_for_agent"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


ACTIVE_JOB_STATUSES = frozenset({
    JobStatus.DOWNLOADING,
    JobStatus.ANALYZING,
    JobStatus.AGENT_RUNNING,
})
BUSY_JOB_STATUSES = frozenset({JobStatus.QUEUED, *ACTIVE_JOB_STATUSES})
RETRYABLE_JOB_STATUSES = frozenset({
    JobStatus.FAILED,
    JobStatus.NEEDS_UPLOAD,
    JobStatus.READY_FOR_AGENT,
})
TERMINAL_JOB_STATUSES = frozenset({
    JobStatus.DONE,
    JobStatus.FAILED,
    JobStatus.CANCELLED,
})


class JobKind(StrEnum):
    ANALYZE = "analyze"
    REVISE = "revise"


class StageStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


class RevisionStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class RevisionKind(StrEnum):
    FEEDBACK = "feedback"
    RESTORE = "restore"


class CaseStatus(StrEnum):
    WIP = ""
    PUBLISHED = "pub"
    DELETED = "del"


class ErrorCode(StrEnum):
    BAD_REQUEST = "bad_request"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    LENGTH_REQUIRED = "length_required"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    INTERNAL_ERROR = "internal_error"

    DOWNLOAD_DISABLED = "download_disabled"
    INVALID_URL = "invalid_url"
    UNSAFE_URL = "unsafe_url"
    DOWNLOAD_COOKIES_REQUIRED = "download_cookies_required"
    DOWNLOAD_XHS_EXPIRED = "download_xhs_expired"
    DOWNLOAD_NO_VIDEO = "download_no_video"
    DOWNLOAD_UNSUPPORTED = "download_unsupported"
    DOWNLOAD_LOGIN_REQUIRED = "download_login_required"
    DOWNLOAD_FORBIDDEN = "download_forbidden"
    DOWNLOAD_NO_FORMATS = "download_no_formats"
    DOWNLOAD_GONE = "download_gone"
    DOWNLOAD_TIMEOUT = "download_timeout"
    DOWNLOAD_FAILED = "download_failed"

    INVALID_VIDEO = "invalid_video"
    TRANSCODE_FAILED = "transcode_failed"
    ANALYZE_TIMEOUT = "analyze_timeout"
    ANALYZE_FAILED = "analyze_failed"
    AGENT_UNAVAILABLE = "agent_unavailable"
    AGENT_FAILED = "agent_failed"
    REPORT_FAILED = "report_failed"

    REVISION_NOT_FOUND = "revision_not_found"
    REVISION_NO_SNAPSHOT = "revision_no_snapshot"
    REVISION_UNCHANGED = "revision_unchanged"
    REVISION_FAILED = "revision_failed"
    CASE_BUSY = "case_busy"
    INVALID_ATTACHMENT = "invalid_attachment"

    SERVER_RESTARTED = "server_restarted"
    JOB_CANCELLED = "job_cancelled"


class CancelToken:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._event = threading.Event()
        self._callbacks: dict[int, Callable[[], None]] = {}
        self._next_id = 0

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout)

    def cancel(self) -> bool:
        with self._lock:
            if self._event.is_set():
                return False
            self._event.set()
            callbacks = list(self._callbacks.values())
            self._callbacks.clear()
        for callback in callbacks:
            self._invoke_safely(callback)
        return True

    def on_cancel(self, cb: Callable[[], None]) -> Callable[[], None]:
        with self._lock:
            if self._event.is_set():
                already_cancelled = True
                token_id = -1
            else:
                already_cancelled = False
                token_id = self._next_id
                self._next_id += 1
                self._callbacks[token_id] = cb
        if already_cancelled:
            self._invoke_safely(cb)
            return lambda: None

        def unregister() -> None:
            with self._lock:
                self._callbacks.pop(token_id, None)

        return unregister

    @staticmethod
    def _invoke_safely(callback: Callable[[], None]) -> None:
        try:
            callback()
        except Exception as exc:
            _logger.warning("Cancel callback failed: %s", exc)
