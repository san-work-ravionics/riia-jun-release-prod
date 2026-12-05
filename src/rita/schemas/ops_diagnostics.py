"""Schemas for the Ops error log and diagnostics endpoints (admin only)."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel


class ErrorEventOut(BaseModel):
    id: int
    occurred_at: datetime
    kind: str
    trace_id: Optional[str] = None
    method: Optional[str] = None
    path: Optional[str] = None
    error_type: Optional[str] = None
    message: Optional[str] = None
    detail: Optional[str] = None

    model_config = {"from_attributes": True}


class ErrorEventsResponse(BaseModel):
    events: list[ErrorEventOut]


class DiagnosticStep(BaseModel):
    group: str                       # analytics | live
    name: str
    ok: bool
    ms: float
    reason: Optional[str] = None     # in-payload reason (no_data, not_logged_in, ...)
    message: Optional[str] = None
    rows: Optional[int] = None
    error_type: Optional[str] = None
    traceback: Optional[str] = None  # tail, only when the step raised


class DiagnosticsResponse(BaseModel):
    check: str
    started_at: datetime
    total_ms: float
    ok: bool
    steps: list[DiagnosticStep]
