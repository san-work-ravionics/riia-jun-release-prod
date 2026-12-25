"""Schemas for the stop-loss feature (Feature 60)."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class StopLossStatus(BaseModel):
    instrument: str
    state: str = "never built"   # never built | running | complete | failed
    stage: str | None = None
    message: str | None = None
    started_at: str | None = None
    finished_at: str | None = None


class StopLossView(BaseModel):
    instrument: str
    instruments: list[str]
    status: StopLossStatus
    snapshot: dict[str, Any] | None = None   # prices, signal_model, stop, trades
    check: dict[str, Any] | None = None      # arms, verdict, importance
