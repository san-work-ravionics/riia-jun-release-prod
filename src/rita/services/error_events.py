"""Best-effort recording of server/browser errors into app_error_events.

Called from the global 500 handler and the client-error endpoint. Opens its own session and
never raises: a failure to record is logged and swallowed, so error handling cannot fail.
"""
from __future__ import annotations

import traceback
from typing import Optional

import structlog

log = structlog.get_logger(__name__)


def traceback_text(exc: BaseException) -> str:
    return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))


def record_error(
    kind: str,
    trace_id: Optional[str] = None,
    method: Optional[str] = None,
    path: Optional[str] = None,
    error_type: Optional[str] = None,
    message: Optional[str] = None,
    detail: Optional[str] = None,
) -> None:
    try:
        from rita.database import SessionLocal
        from rita.repositories.app_error_event import AppErrorEventRepository

        db = SessionLocal()
        try:
            AppErrorEventRepository(db).add(kind, trace_id, method, path, error_type, message, detail)
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001 - recording must never break error handling
        log.warning("error_events.record_failed", error_type=type(exc).__name__, error=str(exc)[:300])


def record_exception(exc: BaseException, trace_id: Optional[str], method: Optional[str],
                     path: Optional[str]) -> None:
    record_error("server", trace_id, method, path, type(exc).__name__, str(exc), traceback_text(exc))
